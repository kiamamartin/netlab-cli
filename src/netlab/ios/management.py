"""Signing in to routers and switches: passwords, users, SSH and the lines."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.management import (
    MAX_MODULUS,
    MIN_MODULUS,
    MIN_MODULUS_V2,
    PROTOCOLS,
    Line,
    LocalUser,
    Management,
    hash_secret,
    type7,
)
from netlab.ios.parser import ArgumentError, CommandSpec

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.devices.base import Device
    from netlab.ios.machine import CliSession

_DEFAULT_NAMES = ("Router", "Switch")


# --- Arguments --------------------------------------------------------------------


def _word(token: str, word: str, index: int) -> None:
    if not (token and word.startswith(token.lower())):
        raise ArgumentError(f"expected {word}", index=index)


def validate_modulus(tokens: list[str]) -> int:
    """``[general-keys] modulus N`` after ``crypto key generate rsa``."""
    index = 0
    if tokens and tokens[0].lower().startswith("g"):
        _word(tokens[0], "general-keys", 0)
        index = 1
    if len(tokens) <= index:
        raise ArgumentError(
            f"give the size of the keys: modulus <{MIN_MODULUS}-{MAX_MODULUS}>", index=index
        )
    _word(tokens[index], "modulus", index)
    if len(tokens) <= index + 1:
        raise ArgumentError(f"missing size <{MIN_MODULUS}-{MAX_MODULUS}>", index=index + 1)
    text = tokens[index + 1]
    if not (text.isascii() and text.isdecimal() and MIN_MODULUS <= int(text) <= MAX_MODULUS):
        raise ArgumentError(f"the size is {MIN_MODULUS}-{MAX_MODULUS} bits", index=index + 1)
    return int(text)


def validate_ssh_version(token: str) -> int:
    if token not in ("1", "2"):
        raise ValueError("the version is 1 or 2")
    return int(token)


def _secret_value(tokens: list[str], start: int) -> str:
    """``[0] VALUE`` from ``start`` on: type 0 means typed as it is."""
    if len(tokens) <= start:
        raise ArgumentError("missing the password", index=start)
    if tokens[start] == "0" and len(tokens) > start + 1:
        start += 1
    elif tokens[start] in ("5", "7", "8", "9") and len(tokens) > start + 1:
        raise ArgumentError("type the password itself; NetLab encrypts it", index=start)
    if len(tokens) > start + 1:
        raise ArgumentError("a password is one word", index=start + 1)
    return tokens[start]


def validate_username(tokens: list[str]) -> LocalUser:
    """``NAME [privilege N] secret|password [0] VALUE``."""
    name = tokens[0]
    privilege, index = 1, 1
    if len(tokens) > 1 and tokens[1].lower().startswith("pr"):
        _word(tokens[1], "privilege", 1)
        if len(tokens) < 3:
            raise ArgumentError("missing level <0-15>", index=2)
        level = tokens[2]
        if not (level.isascii() and level.isdecimal() and int(level) <= 15):
            raise ArgumentError("the level is 0-15", index=2)
        privilege, index = int(level), 3
    if len(tokens) <= index:
        raise ArgumentError("expected secret or password", index=index)
    kind = tokens[index].lower()
    if kind.startswith("s"):
        _word(tokens[index], "secret", index)
        value = _secret_value(tokens, index + 1)
        return LocalUser(name=name, privilege=privilege, secret=hash_secret(value))
    if kind.startswith("pa"):
        _word(tokens[index], "password", index)
        value = _secret_value(tokens, index + 1)
        return LocalUser(name=name, privilege=privilege, password=value)
    raise ArgumentError("expected secret or password", index=index)


def validate_password(tokens: list[str]) -> str:
    """``[0] VALUE`` for ``enable secret``, ``enable password`` and ``password``."""
    return _secret_value(tokens, 0)


def validate_line(tokens: list[str]) -> str:
    """``vty FIRST LAST`` or ``console 0``; all vty lines are one in NetLab."""
    kind = tokens[0].lower()
    if kind and "console".startswith(kind) and kind.startswith("c"):
        if tokens[1:] != ["0"]:
            raise ArgumentError("the console is line 0", index=1)
        return "console"
    if kind and "vty".startswith(kind) and kind.startswith("v"):
        numbers = tokens[1:]
        valid = len(numbers) in (1, 2) and all(n.isascii() and n.isdecimal() for n in numbers)
        if not valid or int(numbers[0]) != 0 or int(numbers[-1]) not in (0, 4, 15):
            raise ArgumentError("use line vty 0 4 or line vty 0 15", index=1)
        return "vty"
    raise ArgumentError("expected vty or console", index=0)


def validate_login(token: str) -> str:
    if not (token and "local".startswith(token.lower())):
        raise ValueError("expected local")
    return "local"


def validate_transport(tokens: list[str]) -> tuple[str, ...]:
    """``ssh|telnet|all|none`` after ``transport input``; ``telnet ssh`` together too."""
    chosen: list[str] = []
    for index, token in enumerate(tokens):
        word = token.lower()
        if word in ("all", "none") and len(tokens) == 1:
            return PROTOCOLS if word == "all" else ()
        if word not in PROTOCOLS or word in chosen:
            raise ArgumentError("expected ssh, telnet, all or none", index=index)
        chosen.append(word)
    return tuple(p for p in PROTOCOLS if p in chosen)


def validate_access_class(tokens: list[str]) -> str:
    """``NAME in``: the list that decides who may connect."""
    if len(tokens) < 2:
        raise ArgumentError("expected in", index=len(tokens))
    if tokens[1].lower() != "in":
        raise ArgumentError("expected in", index=1)
    return tokens[0]


def validate_exec_timeout(tokens: list[str]) -> tuple[int, int]:
    values = []
    for index, token in enumerate(tokens):
        if not (token.isascii() and token.isdecimal() and int(token) <= 35791):
            raise ArgumentError("expected minutes, then seconds", index=index)
        values.append(int(token))
    return values[0], values[1] if len(values) > 1 else 0


def validate_ssh_client(tokens: list[str]) -> tuple[str, IPv4Address]:
    """``[-v 2] -l USER A.B.C.D``."""
    index = 0
    if tokens[:1] == ["-v"]:
        if tokens[1:2] != ["2"]:
            raise ArgumentError("NetLab speaks SSH version 2", index=1)
        index = 2
    if tokens[index : index + 1] != ["-l"]:
        raise ArgumentError("expected -l and a user name", index=index)
    if len(tokens) < index + 3:
        raise ArgumentError("expected -l USER A.B.C.D", index=len(tokens))
    try:
        address = IPv4Address(tokens[index + 2])
    except ValueError as exc:
        raise ArgumentError(str(exc), index=index + 2) from exc
    return tokens[index + 1], address


# --- Handlers ---------------------------------------------------------------------


class ManagementMixin:
    """Passwords, users, keys and the console and vty lines."""

    session: CliSession

    def _management(self) -> Management:
        return self.session.require_managed().management

    def _set(self, **values: object) -> str:
        device = self.session.require_managed()
        device.management = device.management.model_copy(update=values)
        return ""

    def cmd_domain_name(self, name: object) -> str:
        return self._set(domain_name=str(name))

    def cmd_no_domain_name(self, _argument: object) -> str:
        return self._set(domain_name=None)

    def cmd_crypto_key_generate(self, modulus: object) -> str:
        device = self.session.require_managed()
        management = device.management
        if device.hostname in _DEFAULT_NAMES:
            raise InvalidOperationError(f"Please define a hostname other than {device.hostname}.")
        if management.domain_name is None:
            raise InvalidOperationError("Please define a domain-name first.")
        if modulus is None:  # IOS would ask; NetLab takes no answers
            raise InvalidOperationError(
                f"Give the size: crypto key generate rsa modulus <{MIN_MODULUS}-{MAX_MODULUS}>"
            )
        bits = int(str(modulus))
        name = f"{device.hostname}.{management.domain_name}"
        replaced = (
            f"% You already have RSA keys defined named {name}.\n% They will be replaced.\n"
            if management.ssh_enabled else ""
        )
        updates: dict[str, object] = {"rsa_modulus": bits}
        if management.ssh_version == 2 and bits < MIN_MODULUS_V2:
            updates["ssh_version"] = None
        self._set(**updates)
        return (
            f"{replaced}The name for the keys will be: {name}\n"
            f"% The key modulus size is {bits} bits\n"
            f"% Generating {bits} bit RSA keys, keys will be non-exportable...\n"
            "[OK] (elapsed time was 1 seconds)"
        )

    def cmd_crypto_key_zeroize(self, _argument: object) -> str:
        if not self._management().ssh_enabled:
            raise InvalidOperationError("No RSA keys to remove")
        return self._set(rsa_modulus=None, ssh_version=None)

    def cmd_ssh_version(self, version: object) -> str:
        management = self._management()
        if version == 2 and (management.rsa_modulus or 0) < MIN_MODULUS_V2:
            raise InvalidOperationError(
                f"Please create RSA keys to enable SSH (and of atleast {MIN_MODULUS_V2} bits "
                "for SSH v2)."
            )
        return self._set(ssh_version=version)

    def cmd_no_ssh_version(self, _argument: object) -> str:
        return self._set(ssh_version=None)

    def cmd_username(self, user: object) -> str:
        assert isinstance(user, LocalUser)
        return self._set(users={**self._management().users, user.name: user})

    def cmd_no_username(self, name: object) -> str:
        users = dict(self._management().users)
        if users.pop(str(name), None) is None:
            raise InvalidOperationError(f"There is no user {name}")
        return self._set(users=users)

    def cmd_enable_secret(self, value: object) -> str:
        return self._set(enable_secret=hash_secret(str(value)))

    def cmd_no_enable_secret(self, _argument: object) -> str:
        return self._set(enable_secret=None)

    def cmd_enable_password(self, value: object) -> str:
        return self._set(enable_password=str(value))

    def cmd_no_enable_password(self, _argument: object) -> str:
        return self._set(enable_password=None)

    def cmd_password_encryption(self, _argument: object) -> str:
        return self._set(password_encryption=True)

    def cmd_no_password_encryption(self, _argument: object) -> str:
        return self._set(password_encryption=False)

    # Line configuration: the session keeps which line is open.

    def _change_line(self, **values: object) -> str:
        which = self.session.open_line
        line = getattr(self._management(), which).model_copy(update=values)
        return self._set(**{which: line})

    def cmd_line_password(self, value: object) -> str:
        return self._change_line(password=str(value))

    def cmd_no_line_password(self, _argument: object) -> str:
        return self._change_line(password=None)

    def cmd_login(self, local: object) -> str:
        return self._change_line(login="local" if local else "line")

    def cmd_no_login(self, _argument: object) -> str:
        return self._change_line(login="none")

    def cmd_transport_input(self, protocols: object) -> str:
        if self.session.open_line != "vty":
            raise InvalidOperationError("Only the vty lines take connections")
        return self._change_line(transport=protocols)

    def cmd_access_class(self, name: object) -> str:
        if self.session.open_line != "vty":
            raise InvalidOperationError("Only the vty lines take connections")
        return self._change_line(access_class=str(name))

    def cmd_no_access_class(self, _name: object) -> str:
        return self._change_line(access_class=None)

    def cmd_exec_timeout(self, value: object) -> str:
        return self._change_line(exec_timeout=value)

    def cmd_show_ip_ssh(self, _argument: object) -> str:
        return show_ip_ssh(self._management())


# --- Output -----------------------------------------------------------------------


def show_ip_ssh(management: Management) -> str:
    version = {None: "1.99", 1: "1.5", 2: "2.0"}[management.ssh_version]
    if not management.ssh_enabled:
        return (
            f"SSH Disabled - version {version}\n"
            f"%Please create RSA keys to enable SSH (and of atleast {MIN_MODULUS_V2} bits "
            "for SSH v2)."
        )
    return (
        f"SSH Enabled - version {version}\n"
        "Authentication methods:publickey,keyboard-interactive,password\n"
        "Authentication timeout: 120 secs; Authentication retries: 3\n"
        f"Minimum expected Diffie Hellman key size : 2048 bits\n"
        f"IOS Keys in SECSH format(ssh-rsa, base64 encoded): NETLAB ({management.rsa_modulus} bits)"
    )


def _password(management: Management, value: str) -> str:
    return f"7 {type7(value)}" if management.password_encryption else value


def global_config_lines(device: Device) -> list[str]:
    """What comes right after ``hostname``; nothing for the defaults."""
    management: Management = device.management  # type: ignore[attr-defined]
    lines = []
    if management.enable_secret is not None:
        lines.append(f"enable secret 9 {management.enable_secret}")
    if management.enable_password is not None:
        lines.append(f"enable password {_password(management, management.enable_password)}")
    for user in management.users.values():
        privilege = f" privilege {user.privilege}" if user.privilege != 1 else ""
        if user.secret is not None:
            lines.append(f"username {user.name}{privilege} secret 9 {user.secret}")
        else:
            word = _password(management, user.password or "")
            lines.append(f"username {user.name}{privilege} password {word}")
    if management.domain_name is not None:
        lines.append(f"ip domain name {management.domain_name}")
    if management.ssh_version is not None:
        lines.append(f"ip ssh version {management.ssh_version}")
    return lines


def line_config_lines(device: Device) -> list[str]:
    """The lines at the end of the configuration; only what differs from the defaults."""
    management: Management = device.management  # type: ignore[attr-defined]
    lines = []
    for title, line, default in (
        ("line con 0", management.console, Line()),
        ("line vty 0 4", management.vty, Line(login="line")),
    ):
        if line == default:
            continue
        lines.append(title)
        if line.access_class is not None:
            lines.append(f" access-class {line.access_class} in")
        if line.exec_timeout != default.exec_timeout:
            lines.append(f" exec-timeout {line.exec_timeout[0]} {line.exec_timeout[1]}")
        if line.password is not None:
            lines.append(f" password {_password(management, line.password)}")
        if line.login == "local":
            lines.append(" login local")
        elif line.login == "line":
            lines.append(" login")
        if line.transport != default.transport:
            lines.append(f" transport input {' '.join(line.transport) or 'none'}")
    return lines


# --- Registration -----------------------------------------------------------------


def management_specs() -> list[CommandSpec]:
    """CommandSpecs registered on routers and switches."""
    config, line = ConfigMode.GLOBAL_CONFIG, ConfigMode.LINE_CONFIG
    specs = [
        CommandSpec(
            name="ip domain-name", mode=config, pattern=("ip", "domain-"), argument="NAME",
            description="The domain, part of the name of the SSH keys",
        ),
        CommandSpec(name="ip domain name", mode=config, pattern=("ip", "domain", "n"),
                    argument="NAME"),
        CommandSpec(name="no ip domain-name", mode=config, pattern=("no", "ip", "domain-"),
                    argument="[NAME]", argument_min=0),
        CommandSpec(name="no ip domain name", mode=config, pattern=("no", "ip", "domain", "n"),
                    argument="[NAME]", argument_min=0),
        CommandSpec(
            name="crypto key generate rsa", mode=config, pattern=("cry", "k", "g", "r"),
            argument=f"[general-keys] modulus <{MIN_MODULUS}-{MAX_MODULUS}>", argument_min=0,
            argument_max=3, multi_validator=validate_modulus,
            description="Make the keys that SSH needs",
        ),
        CommandSpec(name="crypto key zeroize rsa", mode=config, pattern=("cry", "k", "z", "r"),
                    description="Remove the RSA keys, and with them SSH"),
        CommandSpec(name="ip ssh version", mode=config, pattern=("ip", "ss", "v"),
                    argument="1|2", argument_validator=validate_ssh_version,
                    description="Allow only this version of SSH"),
        CommandSpec(name="no ip ssh version", mode=config, pattern=("no", "ip", "ss", "v"),
                    argument="[1|2]", argument_min=0),
        CommandSpec(
            name="username", mode=config, pattern=("us",),
            argument="NAME [privilege N] secret|password VALUE", argument_max=6, argument_min=1,
            multi_validator=validate_username, description="Add a user for login local",
        ),
        CommandSpec(name="no username", mode=config, pattern=("no", "us"), argument="NAME"),
        CommandSpec(name="enable secret", mode=config, pattern=("en", "s"), argument="[0] VALUE",
                    argument_max=2, multi_validator=validate_password,
                    description="The password for enable, stored as a digest"),
        CommandSpec(name="no enable secret", mode=config, pattern=("no", "en", "s")),
        CommandSpec(name="enable password", mode=config, pattern=("en", "p"),
                    argument="[0] VALUE", argument_max=2, multi_validator=validate_password,
                    description="The password for enable, stored as typed"),
        CommandSpec(name="no enable password", mode=config, pattern=("no", "en", "p")),
        CommandSpec(name="service password-encryption", mode=config, pattern=("se", "password-"),
                    description="Hide the plain passwords in the configuration"),
        CommandSpec(name="no service password-encryption", mode=config,
                    pattern=("no", "se", "password-")),
        CommandSpec(name="line", mode=config, pattern=("li",), argument="vty 0 4|console 0",
                    argument_max=3, multi_validator=validate_line,
                    description="Configure the console or the vty lines"),
        CommandSpec(name="password", mode=line, pattern=("pas",), argument="[0] VALUE",
                    argument_max=2, multi_validator=validate_password,
                    description="The password of this line, for login"),
        CommandSpec(name="no password", mode=line, pattern=("no", "pas")),
        CommandSpec(name="login", mode=line, pattern=("log",), argument="[local]",
                    argument_min=0, argument_validator=validate_login,
                    description="Ask for the line password, or with local for a user"),
        CommandSpec(name="no login", mode=line, pattern=("no", "log")),
        CommandSpec(name="transport input", mode=line, pattern=("tr", "i"),
                    argument="ssh|telnet|all|none", argument_max=2,
                    multi_validator=validate_transport,
                    description="Which protocols the vty lines accept"),
        CommandSpec(name="access-class", mode=line, pattern=("acc",),
                    argument="NAME in", argument_max=2, multi_validator=validate_access_class,
                    description="Let only what this access list permits connect"),
        CommandSpec(name="no access-class", mode=line, pattern=("no", "acc"),
                    argument="NAME in", argument_max=2, multi_validator=validate_access_class),
        CommandSpec(name="exec-timeout", mode=line, pattern=("exec-",),
                    argument="MINUTES [SECONDS]", argument_max=2,
                    multi_validator=validate_exec_timeout,
                    description="Sign out after this long without input"),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.append(CommandSpec(name="show ip ssh", mode=mode, pattern=("sh", "ip", "ss"),
                                 description="Show whether SSH is on, and its version"))
    return specs


def ssh_client_specs() -> list[CommandSpec]:
    """``ssh`` works on every device, like ``telnet``."""
    return [
        CommandSpec(
            name="ssh", mode=mode, pattern=("ss",), argument="[-v 2] -l USER A.B.C.D",
            argument_max=5, multi_validator=validate_ssh_client,
            description="Sign in to a router or switch by SSH",
        )
        for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC)
    ]


__all__ = [
    "ManagementMixin",
    "global_config_lines",
    "line_config_lines",
    "management_specs",
    "show_ip_ssh",
    "ssh_client_specs",
]
