"""Dynamic ARP inspection commands on switches, their configuration lines and ``show``."""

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

_CHECKS = ("src-mac", "dst-mac", "ip")


# --- Arguments --------------------------------------------------------------------


def _is(token: str, word: str) -> bool:
    return bool(token) and word.startswith(token.lower())


def validate_global(tokens: list[str]) -> tuple[str, object]:
    """``vlan LIST`` or ``validate`` with any of ``src-mac``, ``dst-mac`` and ``ip``."""
    if tokens and _is(tokens[0], "vlan"):
        if len(tokens) != 2:
            raise ArgumentError("expected a VLAN list, such as 10,20", index=min(len(tokens), 2))
        try:
            return "vlan", set(parse_vlan_list(tokens[1]))
        except InvalidVlanListError as exc:
            raise ArgumentError(str(exc), index=1) from exc
    if tokens and _is(tokens[0], "validate"):
        chosen: list[str] = []
        for index, token in enumerate(tokens[1:], start=1):
            matches = [check for check in _CHECKS if check.startswith(token.lower())]
            if len(matches) != 1 or matches[0] in chosen:
                raise ArgumentError("expected src-mac, dst-mac or ip", index=index)
            chosen.append(matches[0])
        if not chosen:
            raise ArgumentError("expected src-mac, dst-mac or ip", index=1)
        return "validate", tuple(check for check in _CHECKS if check in chosen)
    raise ArgumentError("expected vlan or validate", index=0)


def validate_no_global(tokens: list[str]) -> tuple[str, object]:
    if len(tokens) == 1 and _is(tokens[0], "validate"):
        return "validate", ()
    return validate_global(tokens)


def validate_interface(tokens: list[str]) -> tuple[str, object]:
    """``trust`` or ``limit rate N``."""
    if len(tokens) == 1 and _is(tokens[0], "trust"):
        return "trust", None
    if tokens and _is(tokens[0], "limit"):
        if len(tokens) < 2 or not _is(tokens[1], "rate"):
            raise ArgumentError("expected rate", index=1)
        if len(tokens) != 3 or not (tokens[2].isdecimal() and int(tokens[2]) <= 2048):
            raise ArgumentError("expected packets per second, 0 to 2048", index=2)
        return "rate", int(tokens[2])
    raise ArgumentError("expected trust or limit rate", index=0)


def validate_no_interface(tokens: list[str]) -> tuple[str, object]:
    if tokens and _is(tokens[0], "limit"):
        return "rate", None
    return validate_interface(tokens)


def validate_show(tokens: list[str]) -> bool:
    if tokens and not _is(tokens[0], "interfaces"):
        raise ArgumentError("expected interfaces", index=0)
    return bool(tokens)


# --- Handlers -----------------------------------------------------------------------


class ArpInspectionMixin:
    """``ip arp inspection`` on switches."""

    session: CliSession

    def cmd_ip_arp_inspection(self, argument: object) -> str:
        """One name for two modes: VLANs in global configuration, trust on a port."""
        switch = self.session.require_switch()
        if argument is None:
            raise InvalidOperationError("Incomplete: give vlan, validate, trust or limit rate")
        what, value = argument  # type: ignore[misc]
        if self.session.mode is ConfigMode.INTERFACE_CONFIG:
            port = self.session.selected_interface()
            if port.is_virtual and not port.name.startswith("Port-channel"):
                raise InvalidOperationError("Only switch ports carry ARP to inspect")
            if what == "trust":
                port.arp_inspection_trust = True
            else:
                port.arp_inspection_rate = value  # type: ignore[assignment]
        elif what == "vlan":
            switch.arp_inspection_vlans = switch.arp_inspection_vlans | value  # type: ignore[operator]
        else:
            switch.arp_inspection_validate = value  # type: ignore[assignment]
        return ""

    def cmd_no_ip_arp_inspection(self, argument: object) -> str:
        switch = self.session.require_switch()
        if argument is None:
            raise InvalidOperationError("Incomplete: give vlan, validate, trust or limit rate")
        what, value = argument  # type: ignore[misc]
        if self.session.mode is ConfigMode.INTERFACE_CONFIG:
            port = self.session.selected_interface()
            if what == "trust":
                port.arp_inspection_trust = False
            else:
                port.arp_inspection_rate = None
        elif what == "vlan":
            switch.arp_inspection_vlans = switch.arp_inspection_vlans - value  # type: ignore[operator]
        else:
            switch.arp_inspection_validate = ()
        return ""

    def cmd_show_arp_inspection(self, interfaces: object) -> str:
        switch = self.session.require_switch()
        return show_interfaces(switch) if interfaces else show_inspection(switch)


# --- Output -------------------------------------------------------------------------


def show_inspection(switch: Switch) -> str:
    checks = ", ".join(switch.arp_inspection_validate) or "none"
    lines = [
        f"Source Mac Validation      : {_on('src-mac' in switch.arp_inspection_validate)}",
        f"Destination Mac Validation : {_on('dst-mac' in switch.arp_inspection_validate)}",
        f"IP Address Validation      : {_on('ip' in switch.arp_inspection_validate)}",
        f"Extra checks               : {checks}",
        "",
        " Vlan     Configuration    Operation",
        " ----     -------------    ---------",
    ]
    for vlan in sorted(switch.arp_inspection_vlans):
        known = vlan in switch.vlans
        lines.append(f" {vlan:<9}{'Enabled':<17}{'Active' if known else 'Inactive'}")
    return "\n".join(lines)


def _on(flag: bool) -> str:
    return "Enabled" if flag else "Disabled"


def show_interfaces(switch: Switch) -> str:
    lines = [
        " Interface        Trust State     Rate (pps)",
        " ---------------  -----------     ----------",
    ]
    for name in switch.interface_names:
        port = switch.get_interface(name)
        if port.is_virtual and not name.startswith("Port-channel"):
            continue
        trust = "Trusted" if port.arp_inspection_trust else "Untrusted"
        default = "None" if port.arp_inspection_trust else "15"
        rate = default if port.arp_inspection_rate is None else str(port.arp_inspection_rate)
        lines.append(f" {port.short_name:<17}{trust:<16}{rate}")
    return "\n".join(lines)


def global_config_lines(switch: Switch) -> list[str]:
    lines = []
    if switch.arp_inspection_vlans:
        lines.append(f"ip arp inspection vlan {format_vlan_list(switch.arp_inspection_vlans)}")
    if switch.arp_inspection_validate:
        lines.append(f"ip arp inspection validate {' '.join(switch.arp_inspection_validate)}")
    return lines


def interface_config_lines(port: Interface) -> list[str]:
    lines = []
    if port.arp_inspection_trust:
        lines.append(" ip arp inspection trust")
    if port.arp_inspection_rate is not None:
        lines.append(f" ip arp inspection limit rate {port.arp_inspection_rate}")
    return lines


# --- Registration -------------------------------------------------------------------


def arp_inspection_specs() -> list[CommandSpec]:
    config, interface = ConfigMode.GLOBAL_CONFIG, ConfigMode.INTERFACE_CONFIG
    specs = [
        CommandSpec(name="ip arp inspection", mode=config, pattern=("ip", "ar", "i"),
                    argument="vlan LIST|validate CHECKS", argument_max=4,
                    multi_validator=validate_global,
                    description="Dynamic ARP inspection: the VLANs, and extra checks"),
        CommandSpec(name="no ip arp inspection", mode=config, pattern=("no", "ip", "ar", "i"),
                    argument="vlan LIST|validate", argument_max=4,
                    multi_validator=validate_no_global),
        CommandSpec(name="ip arp inspection", mode=interface, pattern=("ip", "ar", "i"),
                    argument="trust|limit rate N", argument_max=3,
                    multi_validator=validate_interface,
                    description="Do not check ARP on this port, or limit it"),
        CommandSpec(name="no ip arp inspection", mode=interface,
                    pattern=("no", "ip", "ar", "i"), argument="trust|limit rate",
                    argument_max=3, multi_validator=validate_no_interface),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.append(CommandSpec(name="show ip arp inspection", mode=mode,
                                 pattern=("sh", "ip", "ar", "i"), argument="[interfaces]",
                                 argument_min=0, argument_max=1, multi_validator=validate_show,
                                 description="ARP inspection: VLANs, or the trust of each port"))
    return specs


__all__ = [
    "ArpInspectionMixin",
    "arp_inspection_specs",
    "global_config_lines",
    "interface_config_lines",
    "show_inspection",
    "show_interfaces",
]
