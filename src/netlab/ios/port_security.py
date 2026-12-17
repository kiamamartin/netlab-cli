"""Port security commands on switches, and their output."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode, SwitchportMode
from netlab.core.errors import InvalidInputError, InvalidInterfaceError, InvalidOperationError
from netlab.devices.interface import Interface
from netlab.devices.switch import Switch
from netlab.ios.parser import ArgumentError, CommandSpec, validate_interface_tokens
from netlab.ios.stp import _end, _number, _word
from netlab.network.spanning_tree import _physical_ports
from netlab.network.state import NetworkState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession

_MAX_ADDRESSES = 3072
_MODES = ("protect", "restrict", "shutdown")
_KINDS = {
    "static": "SecureConfigured", "sticky": "SecureSticky", "dynamic": "SecureDynamic",
}


# --- Arguments --------------------------------------------------------------------


def _address(tokens: list[str], index: int) -> str:
    """A hardware address, also as ``02-56-74-41-fc-1f``, in the form IOS prints."""
    if index >= len(tokens):
        raise ArgumentError("missing hardware address", index=len(tokens))
    token = tokens[index].lower()
    digits = re.sub(r"[.:-]", "", token)
    written = (r"([0-9a-f]{1,4}\.){2}[0-9a-f]{1,4}", r"([0-9a-f]{2}[:-]){5}[0-9a-f]{2}")
    if re.fullmatch(written[0], token):
        digits = "".join(part.zfill(4) for part in token.split("."))
    elif not re.fullmatch(written[1], token):
        raise ArgumentError("expected a hardware address, H.H.H", index=index)
    if int(digits[1], 16) % 2:  # sent to a group, so it belongs to no device
        raise ArgumentError("expected the address of one device", index=index)
    return ".".join(digits[n : n + 4] for n in (0, 4, 8))


def validate_setting(tokens: list[str]) -> tuple[str, object]:
    """``maximum N``, ``violation MODE`` or ``mac-address [sticky] H.H.H``."""
    what = _word(tokens, 0, "maximum", "violation", "mac-address")
    if what == "maximum":
        _end(tokens, 2)
        return what, _number(tokens, 1, 1, _MAX_ADDRESSES)
    if what == "violation":
        _end(tokens, 2)
        return what, _word(tokens, 1, *_MODES)
    if len(tokens) > 1 and tokens[1] and "sticky".startswith(tokens[1].lower()):
        _end(tokens, 3)
        return "sticky", _address(tokens, 2) if len(tokens) > 2 else None
    _end(tokens, 2)
    return "static", _address(tokens, 1)


def validate_no_setting(tokens: list[str]) -> tuple[str, object]:
    """As :func:`validate_setting`, but the value may be left out."""
    if len(tokens) == 1:
        what = _word(tokens, 0, "maximum", "violation", "mac-address")
        if what != "mac-address":
            return what, None
    return validate_setting(tokens)


def validate_show(tokens: list[str]) -> tuple[str, str | None]:
    """``[address | interface X]``."""
    what = _word(tokens, 0, "address", "interface")
    if what == "address":
        _end(tokens, 1)
        return what, None
    if len(tokens) < 2:
        raise ArgumentError("missing interface", index=1)
    try:
        return what, validate_interface_tokens(tokens[1:])
    except ArgumentError as exc:
        raise ArgumentError(str(exc), index=exc.index + 1) from exc
    except InvalidInterfaceError as exc:
        raise ArgumentError(str(exc), index=1) from exc


# --- Handlers ---------------------------------------------------------------------


class PortSecurityMixin:
    """``switchport port-security`` and ``show port-security``."""

    session: CliSession

    def _secure_port(self) -> Interface:
        interface = self.session.selected_interface()
        if interface.is_virtual:
            raise InvalidInputError(f"{interface.name} cannot have port security")
        return interface

    def cmd_port_security(self, argument: object) -> str:
        port = self._secure_port()
        if argument is None:
            if port.channel_group is not None:
                raise InvalidOperationError(
                    f"Command rejected: {port.name} is in a channel group."
                )
            if port.switchport_mode is not SwitchportMode.ACCESS:
                kind = "trunk" if port.switchport_mode is SwitchportMode.TRUNK else "dynamic"
                raise InvalidOperationError(
                    f"Command rejected: {port.name} is a {kind} port. "
                    "Port security needs switchport mode access"
                )
            port.port_security = True
            return ""
        what, value = argument  # type: ignore[misc]
        if what == "maximum":
            if value < len(port.secure_addresses):
                raise InvalidOperationError(
                    f"Command rejected: {len(port.secure_addresses)} addresses are configured "
                    f"on {port.short_name}, more than {value}"
                )
            port.secure_maximum = value
        elif what == "violation":
            port.secure_violation = value
        elif value is None:
            port.secure_sticky = True
        else:
            if what == "sticky" and not port.secure_sticky:
                raise InvalidOperationError(
                    "Command rejected: turn sticky learning on first, with "
                    "switchport port-security mac-address sticky"
                )
            addresses = port.secure_addresses | {value: what}
            if len(addresses) > port.secure_maximum:
                raise InvalidOperationError(
                    f"Command rejected: {port.short_name} already has "
                    f"{port.secure_maximum} configured, the maximum. Raise the maximum, or "
                    "remove an address"
                )
            port.secure_addresses = addresses
        return ""

    def cmd_no_port_security(self, argument: object) -> str:
        port = self._secure_port()
        what, value = argument if argument is not None else (None, None)  # type: ignore[misc]
        if what is None:
            port.port_security = False
        elif what == "maximum":
            if len(port.secure_addresses) > 1:
                raise InvalidOperationError(
                    f"Command rejected: {len(port.secure_addresses)} addresses are configured "
                    f"on {port.short_name}, more than 1"
                )
            port.secure_maximum = 1
        elif what == "violation":
            port.secure_violation = "shutdown"
        elif value is None:  # what was sticky is learned again like any other address
            port.secure_sticky = False
            port.secure_addresses = {
                address: kind for address, kind in port.secure_addresses.items()
                if kind != "sticky"
            }
        else:
            port.secure_addresses = {
                address: kind for address, kind in port.secure_addresses.items()
                if (address, kind) != (value, what)
            }
        return ""

    def cmd_show_port_security(self, argument: object) -> str:
        what, name = argument if argument is not None else (None, None)  # type: ignore[misc]
        state, switch = self.session.state, self.session.require_switch()
        if what == "address":
            return show_addresses(state, switch)
        if name is not None:
            port = switch.get_interface(name)
            if port.is_virtual:
                raise InvalidInputError(f"{port.name} cannot have port security")
            return show_interface(state, switch, port)
        return show_summary(state, switch)


# --- Text -------------------------------------------------------------------------


def _secured(switch: Switch) -> list[Interface]:
    return [port for port in _physical_ports(switch) if switch.is_secured(port)]


def _violations(state: NetworkState, switch: Switch, port: Interface) -> int:
    """Refused addresses; like a real switch, ``protect`` does not count them."""
    if port.secure_violation == "protect":
        return 0
    return len(state.topology.port_security(switch.node_id, port.name).refused)


def show_summary(state: NetworkState, switch: Switch) -> str:
    """Render ``show port-security``."""
    line = "-" * 75
    lines = [
        "Secure Port  MaxSecureAddr  CurrentAddr  SecurityViolation  Security Action",
        "                (Count)       (Count)          (Count)",
        line,
    ]
    for port in _secured(switch):
        current = len(state.topology.port_security(switch.node_id, port.name).allowed)
        lines.append(
            f"{port.short_name:>11}{port.secure_maximum:>13}{current:>13}"
            f"{_violations(state, switch, port):>18}{port.secure_violation.capitalize():>19}"
        )
    return "\n".join([*lines, line])


def show_interface(state: NetworkState, switch: Switch, port: Interface) -> str:
    """Render ``show port-security interface X``."""
    addresses = state.topology.port_security(switch.node_id, port.name).allowed
    kinds = list(addresses.values())
    if state.topology.security_shutdown(switch.node_id, port.name):
        status = "Secure-shutdown"
    elif switch.is_secured(port) and state.interface_is_up(switch.node_id, port.name):
        status = "Secure-up"
    else:
        status = "Secure-down"
    values = {
        "Port Security": "Enabled" if port.port_security else "Disabled",
        "Port Status": status,
        "Violation Mode": port.secure_violation.capitalize(),
        "Maximum MAC Addresses": port.secure_maximum,
        "Total MAC Addresses": len(kinds),
        "Configured MAC Addresses": kinds.count("static"),
        "Sticky MAC Addresses": kinds.count("sticky"),
        "Security Violation Count": _violations(state, switch, port),
    }
    return "\n".join(f"{name:<27}: {value}" for name, value in values.items())


def show_addresses(state: NetworkState, switch: Switch) -> str:
    """Render ``show port-security address``."""
    line = "-" * 60
    lines = [
        "               Secure Mac Address Table",
        line,
        "Vlan    Mac Address       Type                Ports",
        "----    -----------       ----                -----",
    ]
    for port in _secured(switch):
        allowed = state.topology.port_security(switch.node_id, port.name).allowed
        lines += [
            f"{port.access_vlan:>4}    {address}    {_KINDS[kind]:<20}{port.short_name}"
            for address, kind in allowed.items()
        ]
    return "\n".join([*lines, line])


def interface_config_lines(
    switch: Switch, interface: Interface, state: NetworkState | None
) -> list[str]:
    """The lines of one port; with ``state``, also the sticky addresses it has learned."""
    start = " switchport port-security"
    lines = []
    if interface.secure_maximum != 1:
        lines.append(f"{start} maximum {interface.secure_maximum}")
    if interface.secure_violation != "shutdown":
        lines.append(f"{start} violation {interface.secure_violation}")
    if interface.secure_sticky:
        lines.append(f"{start} mac-address sticky")
    addresses: dict[str, str] = dict(interface.secure_addresses)
    if interface.secure_sticky and state is not None:
        addresses = state.topology.port_security(switch.node_id, interface.name).allowed
    words = {"static": "", "sticky": "sticky "}
    lines += [
        f"{start} mac-address {words[kind]}{address}"
        for address, kind in addresses.items()
        if kind in words
    ]
    return [*lines, start] if interface.port_security else lines


# --- Registration -----------------------------------------------------------------


def port_security_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on switches."""
    interface = ConfigMode.INTERFACE_CONFIG
    argument = "[maximum N|violation MODE|mac-address H.H.H|mac-address sticky]"
    specs = [
        CommandSpec(
            name="switchport port-security", mode=interface, pattern=("switchport", "p"),
            argument=argument, argument_min=0, argument_max=3, multi_validator=validate_setting,
            description="Limit which devices may use this port",
        ),
        CommandSpec(
            name="no switchport port-security", mode=interface,
            pattern=("no", "switchport", "p"), argument=argument, argument_min=0,
            argument_max=3, multi_validator=validate_no_setting,
        ),
    ]
    specs += [
        CommandSpec(
            name="show port-security", mode=mode, pattern=("sh", "po"),
            argument="[address|interface IF]", argument_min=0, argument_max=3,
            multi_validator=validate_show,
            description="Show the secured ports and the addresses they allow",
        )
        for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC)
    ]
    return specs


__all__ = [
    "PortSecurityMixin",
    "interface_config_lines",
    "port_security_specs",
]
