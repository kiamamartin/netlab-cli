"""Who may manage a router or switch, and how: passwords, users, SSH and lines.

Secrets are kept only as a digest, as IOS keeps them; plain passwords are kept
as typed and shown in type 7 once ``service password-encryption`` is on.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Protocol = Literal["telnet", "ssh"]
PROTOCOLS: tuple[Protocol, ...] = ("telnet", "ssh")
MIN_MODULUS, MAX_MODULUS = 360, 4096
MIN_MODULUS_V2 = 768  # SSH version 2 needs keys at least this long

# The well-known key of Cisco's type 7, which only hides a password from a glance.
_TYPE7_KEY = "dsfd;kfoA,.iyewrkldJKDHSUBsgvca69834ncxv9873254k;fg87"


def hash_secret(secret: str) -> str:
    """The digest of a secret, shown as a type 9 secret."""
    digest = hashlib.sha256(f"netlab:{secret}".encode()).digest()
    return "$9$" + base64.b64encode(digest, altchars=b"./").decode().rstrip("=")[:43]


def type7(password: str, seed: int | None = None) -> str:
    """A password the way ``service password-encryption`` shows it."""
    if seed is None:  # IOS picks one at random; this one stays the same between sessions
        seed = hashlib.sha256(password.encode()).digest()[0] % 16
    return f"{seed:02d}" + "".join(
        f"{ord(character) ^ ord(_TYPE7_KEY[(seed + n) % len(_TYPE7_KEY)]):02X}"
        for n, character in enumerate(password)
    )


class LocalUser(BaseModel):
    """One ``username``: a secret, or a plain password, never both."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    privilege: int = Field(default=1, ge=0, le=15)
    secret: str | None = None  # digest
    password: str | None = None


class Line(BaseModel):
    """The settings of ``line console 0`` or of the vty lines."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    password: str | None = None
    login: Literal["none", "line", "local"] = "none"
    transport: tuple[Protocol, ...] = PROTOCOLS
    exec_timeout: tuple[int, int] = (10, 0)  # minutes, seconds
    access_class: str | None = None  # access list for incoming connections


class Management(BaseModel):
    """Everything about signing in to the device."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    domain_name: str | None = None
    rsa_modulus: int | None = None  # the keys exist when set
    ssh_version: Literal[1, 2] | None = None  # None: both, shown as 1.99
    enable_secret: str | None = None  # digest
    enable_password: str | None = None
    password_encryption: bool = False
    users: dict[str, LocalUser] = Field(default_factory=dict)
    console: Line = Line()
    # As on IOS, the vty lines ask for a password from the start, but have none.
    vty: Line = Line(login="line")

    @property
    def ssh_enabled(self) -> bool:
        return self.rsa_modulus is not None

    def refusal(self, protocol: Protocol, username: str | None = None) -> str | None:
        """Why a remote login by ``protocol`` fails, or ``None`` if it works.

        A password cannot be typed in a single command, so it is taken as right.
        """
        if protocol not in self.vty.transport:
            allowed = " and ".join(self.vty.transport) or "nothing"
            return f"the vty lines accept {allowed} (transport input), not {protocol}"
        if protocol == "ssh" and not self.ssh_enabled:
            return "SSH is off: there are no RSA keys (crypto key generate rsa)"
        if self.vty.login == "line":
            if protocol == "ssh":
                return "SSH needs user names: configure login local on the vty lines"
            if self.vty.password is None:
                return "the vty lines ask for a password, but none is set"
        if self.vty.login == "local":
            if not self.users:
                return "login local, but no user is configured (username)"
            if username is not None and username not in self.users:
                return f"there is no user {username} (username {username} secret ...)"
        if protocol == "ssh" and self.vty.login == "none":
            return "SSH needs user names: configure login local on the vty lines"
        return None


__all__ = [
    "MAX_MODULUS",
    "MIN_MODULUS",
    "MIN_MODULUS_V2",
    "PROTOCOLS",
    "Line",
    "LocalUser",
    "Management",
    "Protocol",
    "hash_secret",
    "type7",
]
