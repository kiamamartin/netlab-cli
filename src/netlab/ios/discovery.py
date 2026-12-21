"""CDP and LLDP commands on routers and switches, their configuration lines and ``show``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.discovery import Discovery
from netlab.ios.parser import ArgumentError, CommandSpec
from netlab.network.discovery import (
    PLATFORMS,
    Neighbor,
    Protocol,
    management_address,
    neighbors,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.devices.interface import Interface
    from netlab.devices.router import Router
    from netlab.devices.switch import Switch
    from netlab.ios.machine import CliSession
    from netlab.network.state import NetworkState

VERSIONS = {
    "router": "Cisco IOS XE Software, Version 16.09.04",
    "switch": "Cisco IOS Software, C2960 Software (C2960-LANBASEK9-M), Version 15.2(7)E2",
}
_RANGES = {  # (setting, lowest, highest)
    "cdp": {"timer": ("cdp_timer", 5, 254), "holdtime": ("cdp_holdtime", 10, 255)},
    "lldp": {"timer": ("lldp_timer", 5, 65534), "holdtime": ("lldp_holdtime", 0, 65535)},
}
_PORT_WORDS = {"cdp": ("enable",), "lldp": ("transmit", "receive")}


# --- Arguments --------------------------------------------------------------------


def _is(token: str, word: str) -> bool:
    return bool(token) and word.startswith(token.lower())


def _validator(protocol: Protocol, negated: bool):  # noqa: ANN202 - a CommandSpec validator
    """``run``, ``timer N``, ``holdtime N``, or a port word: ``enable``, ``transmit``…"""

    def validate(tokens: list[str]) -> tuple[str, int | None]:
        if not tokens:
            raise ArgumentError("expected a keyword", index=0)
        words = ["run", *_RANGES[protocol], *_PORT_WORDS[protocol]]
        matches = [word for word in words if _is(tokens[0], word)]
        if len(matches) != 1:
            raise ArgumentError(f"expected {', '.join(words)}", index=0)
        word = matches[0]
        if word not in _RANGES[protocol] or negated:
            if len(tokens) != 1:
                raise ArgumentError("nothing more is expected", index=1)
            return word, None
        _, low, high = _RANGES[protocol][word]
        if len(tokens) != 2 or not tokens[1].isdecimal() or not low <= int(tokens[1]) <= high:
            raise ArgumentError(f"expected seconds, {low} to {high}", index=1)
        return word, int(tokens[1])

    return validate


def validate_show(tokens: list[str]) -> str:
    """Nothing, ``neighbors`` or ``neighbors detail``."""
    if not tokens:
        return "global"
    if not _is(tokens[0], "neighbors"):
        raise ArgumentError("expected neighbors", index=0)
    if len(tokens) == 1:
        return "neighbors"
    if len(tokens) == 2 and _is(tokens[1], "detail"):
        return "detail"
    raise ArgumentError("expected detail", index=1)


# --- Handlers -----------------------------------------------------------------------


class DiscoveryMixin:
    """``cdp`` and ``lldp`` on routers and switches."""

    session: CliSession

    def cmd_cdp(self, argument: object) -> str:
        return self._discovery("cdp", argument, on=True)

    def cmd_no_cdp(self, argument: object) -> str:
        return self._discovery("cdp", argument, on=False)

    def cmd_lldp(self, argument: object) -> str:
        return self._discovery("lldp", argument, on=True)

    def cmd_no_lldp(self, argument: object) -> str:
        return self._discovery("lldp", argument, on=False)

    def _discovery(self, protocol: Protocol, argument: object, on: bool) -> str:
        """One name for two modes: settings of the device, or of the port."""
        device = self.session.require_managed()
        word, value = argument  # type: ignore[misc]
        port_command = word in _PORT_WORDS[protocol]
        if (self.session.mode is ConfigMode.INTERFACE_CONFIG) != port_command:
            where = "on an interface" if port_command else "in global configuration"
            raise InvalidOperationError(f"{protocol} {word} is configured {where}")
        if port_command:
            port = self.session.selected_interface()
            if port.is_virtual:
                raise InvalidOperationError(f"{protocol.upper()} runs on physical ports only")
            field = "cdp_enabled" if word == "enable" else f"lldp_{word}"
            setattr(port, field, on)
            return ""
        if word == "run":
            update: dict[str, object] = {f"{protocol}_run": on}
        else:
            field = _RANGES[protocol][word][0]
            default = Discovery.model_fields[field].default
            update = {field: value if on else default}
        device.discovery = device.discovery.model_copy(update=update)
        return ""

    def cmd_show_cdp(self, what: object) -> str:
        return self._show("cdp", what)

    def cmd_show_lldp(self, what: object) -> str:
        return self._show("lldp", what)

    def _show(self, protocol: Protocol, what: object) -> str:
        device = self.session.require_managed()
        if not getattr(device.discovery, f"{protocol}_run"):
            return f"% {protocol.upper()} is not enabled"
        if what in (None, "global"):  # nothing typed after it
            return show_cdp(device) if protocol == "cdp" else show_lldp(device)
        found = neighbors(self.session.state, device, protocol)
        if protocol == "cdp":
            if what == "detail":
                return cdp_detail(self.session.state, found)
            return cdp_table(found)
        return lldp_detail(self.session.state, found) if what == "detail" else lldp_table(found)


# --- Output -------------------------------------------------------------------------


def _cdp_port(name: str) -> str:
    """``GigabitEthernet0/1`` as CDP's table shows it: ``Gig 0/1``."""
    for long, short in (("GigabitEthernet", "Gig "), ("FastEthernet", "Fas "),
                        ("Ethernet", "Eth "), ("Port-channel", "Po")):
        if name.startswith(long):
            return short + name[len(long):]
    return name


def _kind(device: Router | Switch) -> str:
    return device.device_type.value


def show_cdp(device: Router | Switch) -> str:
    return "\n".join([
        "Global CDP information:",
        f"        Sending CDP packets every {device.discovery.cdp_timer} seconds",
        f"        Sending a holdtime value of {device.discovery.cdp_holdtime} seconds",
        "        Sending CDPv2 advertisements is  enabled",
    ])


def show_lldp(device: Router | Switch) -> str:
    return "\n".join([
        "Global LLDP Information:",
        "    Status: ACTIVE",
        f"    LLDP advertisements are sent every {device.discovery.lldp_timer} seconds",
        f"    LLDP hold time advertised is {device.discovery.lldp_holdtime} seconds",
        "    LLDP interface reinitialisation delay is 2 seconds",
    ])


def cdp_table(found: list[Neighbor]) -> str:
    lines = [
        "Capability Codes: R - Router, T - Trans Bridge, B - Source Route Bridge",
        "                  S - Switch, H - Host, I - IGMP, r - Repeater, P - Phone,",
        "                  D - Remote, C - CVTA, M - Two-port Mac Relay",
        "",
        "Device ID        Local Intrfce     Holdtme    Capability  Platform  Port ID",
    ]
    for entry in found:
        other = entry.device
        capability = "R B S I" if _kind(other) == "router" else "S I"
        platform = PLATFORMS[_kind(other)].removeprefix("cisco ")[:9]
        lines.append(
            f"{other.hostname:<17}{_cdp_port(entry.local_port):<18}"
            f"{other.discovery.cdp_holdtime:<11}{capability:>10}  {platform:<10}"
            f"{_cdp_port(entry.remote_port)}"
        )
    lines += ["", f"Total cdp entries displayed : {len(found)}"]
    return "\n".join(lines)


def _vlan_line(port: Interface) -> list[str]:
    mode = port.switchport_mode.value
    if mode == "trunk":
        return [f"Native VLAN: {port.native_vlan}"]
    if mode == "access":
        return [f"Native VLAN: {port.access_vlan}"]
    return []


def cdp_detail(state: NetworkState, found: list[Neighbor]) -> str:
    lines: list[str] = []
    for entry in found:
        other = entry.device
        address = management_address(other, entry.remote_port)
        addresses = [f"  IP address: {address}"] if address else []
        capabilities = "Router Source-Route-Bridge Switch IGMP" if _kind(other) == "router" else (
            "Switch IGMP"
        )
        lines += [
            "-------------------------",
            f"Device ID: {other.hostname}",
            "Entry address(es): ",
            *addresses,
            f"Platform: {PLATFORMS[_kind(other)]},  Capabilities: {capabilities} ",
            f"Interface: {entry.local_port},  Port ID (outgoing port): {entry.remote_port}",
            f"Holdtime : {other.discovery.cdp_holdtime} sec",
            "",
            "Version :",
            VERSIONS[_kind(other)],
            "",
            "advertisement version: 2",
            *_vlan_line(other.get_interface(entry.remote_port)),
            "Duplex: full",
            "Management address(es): ",
            *addresses,
            "",
        ]
    lines.append(f"Total cdp entries displayed : {len(found)}")
    return "\n".join(lines)


def lldp_table(found: list[Neighbor]) -> str:
    lines = [
        "Capability codes:",
        "    (R) Router, (B) Bridge, (T) Telephone, (C) DOCSIS Cable Device",
        "    (W) WLAN Access Point, (P) Repeater, (S) Station, (O) Other",
        "",
        "Device ID           Local Intf     Hold-time  Capability      Port ID",
    ]
    for entry in found:
        other = entry.device
        capability = "R" if _kind(other) == "router" else "B"
        local = other.get_interface(entry.remote_port).short_name
        lines.append(
            f"{other.hostname:<20}{_short(entry.local_port):<15}"
            f"{other.discovery.lldp_holdtime:<11}{capability:<16}{local}"
        )
    lines += ["", f"Total entries displayed: {len(found)}"]
    return "\n".join(lines)


def _short(name: str) -> str:
    from netlab.devices.interface import short_interface_name

    return short_interface_name(name)


def lldp_detail(state: NetworkState, found: list[Neighbor]) -> str:
    lines: list[str] = []
    for entry in found:
        other = entry.device
        port = other.get_interface(entry.remote_port)
        address = management_address(other, entry.remote_port)
        capability = "R" if _kind(other) == "router" else "B"
        lines += [
            "------------------------------------------------",
            f"Local Intf: {_short(entry.local_port)}",
            f"Chassis id: {other.mac_address(entry.remote_port)}",
            f"Port id: {port.short_name}",
            f"Port Description: {port.description or port.name}",
            f"System Name: {other.hostname}",
            "",
            "System Description: ",
            VERSIONS[_kind(other)],
            "",
            f"Time remaining: {other.discovery.lldp_holdtime} seconds",
            f"System Capabilities: {capability}",
            f"Enabled Capabilities: {capability}",
            "Management Addresses:",
            f"    IP: {address}" if address else "    not advertised",
            "",
        ]
    lines.append(f"Total entries displayed: {len(found)}")
    return "\n".join(lines)


def global_config_lines(device: Router | Switch) -> list[str]:
    settings, default = device.discovery, Discovery()
    lines = []
    for protocol in ("cdp", "lldp"):
        for word, (field, _low, _high) in _RANGES[protocol].items():
            if getattr(settings, field) != getattr(default, field):
                lines.append(f"{protocol} {word} {getattr(settings, field)}")
    if not settings.cdp_run:
        lines.append("no cdp run")
    if settings.lldp_run:
        lines.append("lldp run")
    return lines


def interface_config_lines(port: Interface) -> list[str]:
    lines = []
    if not port.cdp_enabled:
        lines.append(" no cdp enable")
    if not port.lldp_transmit:
        lines.append(" no lldp transmit")
    if not port.lldp_receive:
        lines.append(" no lldp receive")
    return lines


# --- Registration -------------------------------------------------------------------


def discovery_specs() -> list[CommandSpec]:
    """``cdp`` and ``lldp`` in global and interface configuration, and their ``show``."""
    specs = []
    for protocol, prefix in (("cdp", "cd"), ("lldp", "ll")):
        for mode, argument in (
            (ConfigMode.GLOBAL_CONFIG, "run|timer N|holdtime N"),
            (ConfigMode.INTERFACE_CONFIG, " | ".join(_PORT_WORDS[protocol])),
        ):
            specs.append(CommandSpec(
                name=protocol, mode=mode, pattern=(prefix,), argument=argument,
                argument_max=2, multi_validator=_validator(protocol, negated=False),
                description=f"{protocol.upper()}: neighbors that cables connect"))
            specs.append(CommandSpec(
                name=f"no {protocol}", mode=mode, pattern=("no", prefix), argument=argument,
                argument_max=2, multi_validator=_validator(protocol, negated=True)))
        for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
            specs.append(CommandSpec(
                name=f"show {protocol}", mode=mode, pattern=("sh", prefix),
                argument="[neighbors [detail]]", argument_min=0, argument_max=2,
                multi_validator=validate_show,
                description=f"{protocol.upper()} settings, or the neighbors it found"))
    return specs


__all__ = [
    "DiscoveryMixin",
    "discovery_specs",
    "global_config_lines",
    "interface_config_lines",
]
