"""DHCP snooping commands on switches, their configuration lines and ``show``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError, InvalidVlanListError
from netlab.devices.interface import format_vlan_list, parse_vlan_list
from netlab.ios.parser import ArgumentError, CommandSpec

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.devices.interface import Interface
    from netlab.devices.switch import Switch
    from netlab.ios.machine import CliSession
    from netlab.network.state import NetworkState


# --- Arguments --------------------------------------------------------------------


def _is(token: str, word: str, shortest: int = 1) -> bool:
    return len(token) >= shortest and word.startswith(token.lower())


def validate_global(tokens: list[str]) -> tuple[str, object]:
    """Nothing, ``vlan LIST`` or ``information option``."""
    if not tokens:
        return "on", None
    if _is(tokens[0], "vlan"):
        if len(tokens) != 2:
            raise ArgumentError("expected a VLAN list, such as 10,20", index=min(len(tokens), 2))
        try:
            return "vlan", set(parse_vlan_list(tokens[1]))
        except InvalidVlanListError as exc:
            raise ArgumentError(str(exc), index=1) from exc
    if _is(tokens[0], "information") and len(tokens) == 2 and _is(tokens[1], "option"):
        return "option", None
    raise ArgumentError("expected vlan or information option", index=0)


def validate_interface(tokens: list[str]) -> tuple[str, object]:
    """``trust`` or ``limit rate N``."""
    if len(tokens) == 1 and _is(tokens[0], "trust"):
        return "trust", None
    if tokens and _is(tokens[0], "limit"):
        if len(tokens) < 2 or not _is(tokens[1], "rate"):
            raise ArgumentError("expected rate", index=1)
        if len(tokens) != 3 or not (tokens[2].isdecimal() and 1 <= int(tokens[2]) <= 2048):
            raise ArgumentError("expected packets per second, 1 to 2048", index=2)
        return "rate", int(tokens[2])
    raise ArgumentError("expected trust or limit rate", index=0)


def validate_no_interface(tokens: list[str]) -> tuple[str, object]:
    """``trust`` or ``limit rate``, with or without the number."""
    if tokens and _is(tokens[0], "limit"):
        return "rate", None
    return validate_interface(tokens)


def validate_show(tokens: list[str]) -> bool:
    if tokens and not _is(tokens[0], "binding"):
        raise ArgumentError("expected binding", index=0)
    return bool(tokens)


# --- Handlers -----------------------------------------------------------------------


class DhcpSnoopingMixin:
    """``ip dhcp snooping`` on switches."""

    session: CliSession

    def cmd_dhcp_snooping(self, argument: object) -> str:
        what, value = argument or ("on", None)  # type: ignore[misc]  # nothing typed after it
        switch = self.session.require_switch()
        if what == "on":
            switch.dhcp_snooping = True
        elif what == "vlan":
            switch.dhcp_snooping_vlans = switch.dhcp_snooping_vlans | value  # type: ignore[operator]
        else:
            switch.dhcp_snooping_option82 = True
        return ""

    def cmd_no_dhcp_snooping(self, argument: object) -> str:
        what, value = argument or ("on", None)  # type: ignore[misc]
        switch = self.session.require_switch()
        if what == "on":
            switch.dhcp_snooping = False
        elif what == "vlan":
            switch.dhcp_snooping_vlans = switch.dhcp_snooping_vlans - value  # type: ignore[operator]
        else:
            switch.dhcp_snooping_option82 = False
        return ""

    def cmd_dhcp_snooping_port(self, argument: object) -> str:
        what, value = argument  # type: ignore[misc]
        self.session.require_switch()
        port = self.session.selected_interface()
        if what == "trust":
            port.dhcp_snooping_trust = True
        else:
            port.dhcp_snooping_rate = value  # type: ignore[assignment]
        return ""

    def cmd_no_dhcp_snooping_port(self, argument: object) -> str:
        what, _value = argument  # type: ignore[misc]
        port = self.session.selected_interface()
        if what == "trust":
            port.dhcp_snooping_trust = False
        else:
            port.dhcp_snooping_rate = None
        return ""

    def cmd_ip_dhcp_snooping(self, argument: object) -> str:
        """One name for two modes: the switch in global configuration, a port in its own."""
        if self.session.mode is ConfigMode.INTERFACE_CONFIG:
            if argument is None:
                raise InvalidOperationError("Give trust or limit rate on a port")
            return self.cmd_dhcp_snooping_port(argument)
        return self.cmd_dhcp_snooping(argument)

    def cmd_no_ip_dhcp_snooping(self, argument: object) -> str:
        if self.session.mode is ConfigMode.INTERFACE_CONFIG:
            if argument is None:
                raise InvalidOperationError("Give trust or limit rate on a port")
            return self.cmd_no_dhcp_snooping_port(argument)
        return self.cmd_no_dhcp_snooping(argument)

    def cmd_show_dhcp_snooping(self, binding: object) -> str:
        switch = self.session.require_switch()
        if binding:
            return show_binding(self.session.state, switch)
        return show_snooping(switch)


# --- Output -------------------------------------------------------------------------


def show_snooping(switch: Switch) -> str:
    vlans = format_vlan_list(switch.dhcp_snooping_vlans) if switch.dhcp_snooping_vlans else ""
    working = vlans if switch.dhcp_snooping else ""
    lines = [
        f"Switch DHCP snooping is {'enabled' if switch.dhcp_snooping else 'disabled'}",
        "DHCP snooping is configured on following VLANs:",
        vlans or "none",
        "DHCP snooping is operational on following VLANs:",
        working or "none",
        "Insertion of option 82 is "
        f"{'enabled' if switch.dhcp_snooping_option82 else 'disabled'}",
        "",
        f"{'Interface':<27}{'Trusted':<11}Rate limit (pps)",
        f"{'-' * 25}  {'-' * 7}    {'-' * 16}",
    ]
    for name in switch.interface_names:
        port = switch.get_interface(name)
        if port.dhcp_snooping_trust or port.dhcp_snooping_rate is not None:
            rate = str(port.dhcp_snooping_rate) if port.dhcp_snooping_rate else "unlimited"
            lines.append(f"{name:<27}{'yes' if port.dhcp_snooping_trust else 'no':<11}{rate}")
    return "\n".join(lines)


def show_binding(state: NetworkState, switch: Switch) -> str:
    from netlab.network.dhcp_snooping import bindings

    lines = [
        "MacAddress          IpAddress        Lease(sec)  Type           VLAN  Interface",
        "------------------  ---------------  ----------  -------------  ----  "
        "--------------------",
    ]
    found = bindings(state, switch)
    for host, name, vlan in found:
        interface = next(iter(host.interfaces.values()))
        mac = host.mac_address(interface.name).replace(".", "")
        mac = ":".join(mac[i : i + 2] for i in range(0, 12, 2)).upper()
        lines.append(
            f"{mac:<20}{interface.ip_address!s:<17}{86400:<12}{'dhcp-snooping':<15}"
            f"{vlan:<6}{name}"
        )
    lines.append(f"Total number of bindings: {len(found)}")
    return "\n".join(lines)


def global_config_lines(switch: Switch) -> list[str]:
    lines = []
    if switch.dhcp_snooping_vlans:
        lines.append(f"ip dhcp snooping vlan {format_vlan_list(switch.dhcp_snooping_vlans)}")
    if not switch.dhcp_snooping_option82:
        lines.append("no ip dhcp snooping information option")
    if switch.dhcp_snooping:
        lines.append("ip dhcp snooping")
    return lines


def interface_config_lines(port: Interface) -> list[str]:
    lines = []
    if port.dhcp_snooping_trust:
        lines.append(" ip dhcp snooping trust")
    if port.dhcp_snooping_rate is not None:
        lines.append(f" ip dhcp snooping limit rate {port.dhcp_snooping_rate}")
    return lines


# --- Registration -------------------------------------------------------------------


def dhcp_snooping_specs() -> list[CommandSpec]:
    config, interface = ConfigMode.GLOBAL_CONFIG, ConfigMode.INTERFACE_CONFIG
    specs = [
        CommandSpec(name="ip dhcp snooping", mode=config, pattern=("ip", "dh", "sn"),
                    argument="[vlan LIST|information option]", argument_min=0, argument_max=2,
                    multi_validator=validate_global,
                    description="DHCP snooping: turn it on, and choose the VLANs"),
        CommandSpec(name="no ip dhcp snooping", mode=config, pattern=("no", "ip", "dh", "sn"),
                    argument="[vlan LIST|information option]", argument_min=0, argument_max=2,
                    multi_validator=validate_global),
        CommandSpec(name="ip dhcp snooping", mode=interface, pattern=("ip", "dh", "sn"),
                    argument="trust|limit rate N", argument_max=3,
                    multi_validator=validate_interface,
                    description="Trust DHCP server messages on this port, or limit requests"),
        CommandSpec(name="no ip dhcp snooping", mode=interface, pattern=("no", "ip", "dh", "sn"),
                    argument="trust|limit rate", argument_max=3,
                    multi_validator=validate_no_interface),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.append(CommandSpec(name="show ip dhcp snooping", mode=mode,
                                 pattern=("sh", "ip", "dh", "sn"), argument="[binding]",
                                 argument_min=0, argument_max=1, multi_validator=validate_show,
                                 description="DHCP snooping settings, or the leases it saw"))
    return specs


__all__ = [
    "DhcpSnoopingMixin",
    "dhcp_snooping_specs",
    "global_config_lines",
    "interface_config_lines",
    "show_binding",
    "show_snooping",
]
