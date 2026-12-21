"""IPv6 commands: addresses, ``ipv6 unicast-routing``, static routes and ``show``."""

from __future__ import annotations

from ipaddress import AddressValueError, IPv6Address, IPv6Interface, NetmaskValueError
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.interface import canonical_interface_name, is_interface_type
from netlab.devices.ipv6 import LINK_LOCAL, Ipv6Address, Ipv6Route, eui64, ios_text
from netlab.ios.parser import ArgumentError, CommandSpec

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.devices.base import Device
    from netlab.devices.host import Host
    from netlab.devices.interface import Interface
    from netlab.devices.router import Router
    from netlab.ios.machine import CliSession
    from netlab.network.state import NetworkState


# --- Arguments --------------------------------------------------------------------


def _address(token: str, index: int) -> IPv6Address:
    try:
        return IPv6Address(token)
    except AddressValueError as exc:
        raise ArgumentError("expected an IPv6 address, such as 2001:DB8::1", index=index) from exc


def _prefix(token: str, index: int) -> IPv6Interface:
    if "/" not in token:
        raise ArgumentError("expected an address and a prefix length, such as 2001:DB8::1/64",
                            index=index)
    try:
        return IPv6Interface(token)
    except (AddressValueError, NetmaskValueError, ValueError) as exc:
        raise ArgumentError("expected an address and a prefix length, such as 2001:DB8::1/64",
                            index=index) from exc


def validate_interface_address(tokens: list[str]) -> tuple[str, IPv6Interface | IPv6Address]:
    """``X:X::X/N [eui-64]`` or ``FE80::X link-local``."""
    if len(tokens) == 2 and "link-local".startswith(tokens[1].lower()) and len(tokens[1]) > 1:
        address = _address(tokens[0], 0)
        if address not in LINK_LOCAL:
            raise ArgumentError("a link-local address starts with FE80", index=0)
        return "link-local", address
    address = _prefix(tokens[0], 0)
    if len(tokens) == 2:
        if not "eui-64".startswith(tokens[1].lower()):
            raise ArgumentError("expected eui-64 or link-local", index=1)
        return "eui-64", address
    return "global", address


def validate_no_interface_address(tokens: list[str]) -> object:
    """Nothing removes every address; otherwise the one named."""
    return validate_interface_address(tokens) if tokens else None


def validate_host_address(tokens: list[str]) -> object:
    """On a host: ``X:X::X/N``, or ``autoconfig`` for SLAAC."""
    if len(tokens) == 1 and "autoconfig".startswith(tokens[0].lower()) and tokens[0][:1].isalpha():
        return "autoconfig"
    if len(tokens) > 1:
        raise ArgumentError("unexpected word", index=1)
    return _prefix(tokens[0], 0)


def validate_gateway(tokens: list[str]) -> IPv6Address:
    return _address(tokens[0], 0)


def validate_route(tokens: list[str]) -> Ipv6Route:
    """``PREFIX/N [INTERFACE] [NEXT-HOP] [DISTANCE]``; one of interface and next hop at least."""
    network = _prefix(tokens[0], 0).network
    if network.network_address != _prefix(tokens[0], 0).ip:
        raise ArgumentError("give the network itself, such as 2001:DB8:1::/64", index=0)
    index, interface, next_hop, distance = 1, None, None, 1
    if index < len(tokens) and not _looks_like_address(tokens[index]):
        word = tokens[index]
        if is_interface_type(word) and index + 1 < len(tokens):
            word, index = word + tokens[index + 1], index + 1
        try:
            interface = canonical_interface_name(word)
        except Exception as exc:  # the parser's own error type varies
            raise ArgumentError("expected an interface or a next hop", index=index) from exc
        index += 1
    if index < len(tokens) and _looks_like_address(tokens[index]):
        next_hop = _address(tokens[index], index)
        index += 1
    if index < len(tokens):
        token = tokens[index]
        if not (token.isdecimal() and 1 <= int(token) <= 254) or index + 1 < len(tokens):
            raise ArgumentError("expected a distance from 1 to 254", index=index)
        distance = int(token)
    if interface is None and next_hop is None:
        raise ArgumentError("expected an interface or a next hop", index=len(tokens))
    if next_hop is not None and next_hop in LINK_LOCAL and interface is None:
        raise ArgumentError("a link-local next hop needs the interface before it", index=1)
    return Ipv6Route(network=network, interface=interface, next_hop=next_hop, distance=distance)


def validate_no_route(tokens: list[str]) -> Ipv6Route:
    return validate_route(tokens)


def validate_ping_target(tokens: list[str]) -> str:
    """``A.B.C.D``, ``X:X::X`` or ``ipv6 X:X::X``."""
    from ipaddress import IPv4Address

    if len(tokens) == 2:
        if tokens[0].lower() != "ipv6":
            raise ArgumentError("unexpected word", index=1)
        return str(_address(tokens[1], 1))
    if ":" in tokens[0]:
        return str(_address(tokens[0], 0))
    try:
        return str(IPv4Address(tokens[0]))
    except AddressValueError as exc:
        raise ArgumentError("expected an address", index=0) from exc


def _looks_like_address(token: str) -> bool:
    return ":" in token


# --- Handlers -----------------------------------------------------------------------


class Ipv6Mixin:
    """IPv6 on routers and hosts."""

    session: CliSession

    # Routers

    def cmd_ipv6_unicast_routing(self, _argument: object) -> str:
        self.session.require_router().ipv6_routing = True
        return ""

    def cmd_no_ipv6_unicast_routing(self, _argument: object) -> str:
        self.session.require_router().ipv6_routing = False
        return ""

    def cmd_ipv6_address(self, argument: object) -> str:
        kind, value = argument  # type: ignore[misc]
        device = self.session.require_router()
        interface = self.session.selected_interface()
        if kind == "link-local":
            interface.ipv6_link_local = value
            return ""
        assert isinstance(value, IPv6Interface)
        eui = kind == "eui-64"
        if eui:
            if value.network.prefixlen > 64:
                raise InvalidOperationError("EUI-64 needs a prefix of /64 or shorter")
            mac = device.mac_address(interface.name)
            value = IPv6Interface(f"{eui64(value.network, mac)}/{value.network.prefixlen}")
        if value.ip in LINK_LOCAL or value.ip.is_multicast or value.ip.is_unspecified:
            raise InvalidOperationError(f"{ios_text(value)} is not a global unicast address")
        _no_overlap(device, interface, value)
        kept = [a for a in interface.ipv6_addresses if a.address.ip != value.ip]
        interface.ipv6_addresses = [*kept, Ipv6Address(address=value, eui64=eui)]
        return ""

    def cmd_no_ipv6_address(self, argument: object) -> str:
        interface = self.session.selected_interface()
        if argument is None:
            interface.ipv6_addresses = []
            interface.ipv6_link_local = None
            return ""
        kind, value = argument  # type: ignore[misc]
        if kind == "link-local":
            if interface.ipv6_link_local != value:
                raise InvalidOperationError("That link-local address is not configured")
            interface.ipv6_link_local = None
            return ""
        kept = [
            a for a in interface.ipv6_addresses
            if not (a.address == value or (kind == "eui-64" and a.eui64
                                           and a.address.network == value.network))
        ]
        if len(kept) == len(interface.ipv6_addresses):
            raise InvalidOperationError("That address is not configured")
        interface.ipv6_addresses = kept
        return ""

    def cmd_ipv6_enable(self, _argument: object) -> str:
        self.session.selected_interface().ipv6_enabled = True
        return ""

    def cmd_no_ipv6_enable(self, _argument: object) -> str:
        self.session.selected_interface().ipv6_enabled = False
        return ""

    def cmd_ipv6_route(self, route: object) -> str:
        assert isinstance(route, Ipv6Route)
        router = self.session.require_router()
        if route.interface is not None and route.interface not in router.interfaces:
            raise InvalidOperationError(f"{route.interface} does not exist")
        kept = [
            r for r in router.ipv6_routes
            if (r.network, r.interface, r.next_hop) != (route.network, route.interface,
                                                       route.next_hop)
        ]
        router.ipv6_routes = [*kept, route]
        return ""

    def cmd_no_ipv6_route(self, route: object) -> str:
        assert isinstance(route, Ipv6Route)
        router = self.session.require_router()
        kept = [
            r for r in router.ipv6_routes
            if (r.network, r.interface, r.next_hop) != (route.network, route.interface,
                                                       route.next_hop)
        ]
        if len(kept) == len(router.ipv6_routes):
            raise InvalidOperationError("No matching route to delete")
        router.ipv6_routes = kept
        return ""

    def cmd_show_ipv6_interface_brief(self, _argument: object) -> str:
        return show_ipv6_interface_brief(self.session.state, self.session.require_router())

    def cmd_show_ipv6_route(self, _argument: object) -> str:
        return show_ipv6_route(self.session.state, self.session.require_router())

    # Hosts

    def cmd_host_ipv6_address(self, value: object) -> str:
        interface = self.session.default_host_interface()
        if value == "autoconfig":
            interface.ipv6_addresses = []
            interface.ipv6_autoconfig = True
            return ""
        assert isinstance(value, IPv6Interface)
        if value.ip in LINK_LOCAL or value.ip.is_multicast or value.ip.is_unspecified:
            raise InvalidOperationError(f"{ios_text(value)} is not a global unicast address")
        interface.ipv6_autoconfig = False
        interface.ipv6_addresses = [Ipv6Address(address=value)]
        return ""

    def cmd_host_no_ipv6_address(self, _argument: object) -> str:
        interface = self.session.default_host_interface()
        interface.ipv6_addresses = []
        interface.ipv6_autoconfig = False
        return ""

    def cmd_host_ipv6_gateway(self, address: object) -> str:
        self.session.require_host().ipv6_gateway = address  # type: ignore[assignment]
        return ""


def _no_overlap(router: Router, interface: Interface, address: IPv6Interface) -> None:
    for other in router.interfaces.values():
        if other.name == interface.name:
            continue
        for configured in other.ipv6_addresses:
            if configured.address.network.overlaps(address.network):
                raise InvalidOperationError(
                    f"{ios_text(address.network)} overlaps with {other.name}"
                )


# --- Output -------------------------------------------------------------------------


def ping6(state: NetworkState, device: Device, address: str) -> str:
    """Five echos to an IPv6 address, worded as for IPv4."""
    from netlab.network.ipv6 import can_ping

    target = IPv6Address(address)
    if target in LINK_LOCAL:
        return "% A link-local address needs an output interface: ping a global address"
    answered = 5 if can_ping(state, device.node_id, target) else 0
    return "\n".join(
        [
            "Type escape sequence to abort.",
            f"Sending 5, 100-byte ICMP Echos to {ios_text(target)}, timeout is 2 seconds:",
            "!" * answered + "." * (5 - answered),
            f"Success rate is {answered * 20} percent ({answered}/5)",
        ]
    )


def show_ipv6_interface_brief(state: NetworkState, router: Router) -> str:
    from netlab.network.ipv6 import global_addresses, link_local
    from netlab.verification.show_ip import _interface_status

    lines = []
    for name in router.interface_names:
        interface = router.get_interface(name)
        status, protocol = _interface_status(state, router, name)
        lines.append(f"{name:<23}[{status}/{protocol}]")
        local = link_local(router, interface)
        if local is None:
            lines.append("    unassigned")
            continue
        lines.append(f"    {ios_text(local)}")
        lines += [f"    {ios_text(a.ip)}" for a in global_addresses(state, router, interface)]
    return "\n".join(lines)


def show_ipv6_route(state: NetworkState, router: Router) -> str:
    from netlab.network.ipv6 import routing_table

    table = routing_table(state, router)
    lines = [
        f"IPv6 Routing Table - default - {len(table) + 1} entries",
        "Codes: C - Connected, L - Local, S - Static",
    ]
    for route in sorted(table, key=lambda r: (r.code != "S", r.network.prefixlen != 0)):
        if route.code in "CL":
            metric = "[0/0]"
            how = "directly connected" if route.code == "C" else "receive"
            via = f"     via {route.interface}, {how}"
        else:
            metric = f"[{route.distance}/0]"
            parts = [p for p in (route.interface, route.next_hop and ios_text(route.next_hop)) if p]
            via = f"     via {', '.join(str(p) for p in parts)}"
            if route.next_hop is None:
                via += ", directly connected"
        lines += [f"{route.code}   {ios_text(route.network)} {metric}", via]
    lines += ["L   FF00::/8 [0/0]", "     via Null0, receive"]
    return "\n".join(lines)


def interface_config_lines(device: Device, interface: Interface) -> list[str]:
    """The IPv6 lines of an interface in the running configuration."""
    lines = []
    if interface.ipv6_link_local is not None:
        lines.append(f" ipv6 address {ios_text(interface.ipv6_link_local)} link-local")
    if interface.ipv6_autoconfig:
        lines.append(" ipv6 address autoconfig")
    for configured in interface.ipv6_addresses:
        if configured.eui64:
            lines.append(f" ipv6 address {ios_text(configured.address.network)} eui-64")
        else:
            lines.append(f" ipv6 address {ios_text(configured.address)}")
    if interface.ipv6_enabled:
        lines.append(" ipv6 enable")
    return lines


def global_config_lines(device: Device) -> list[str]:
    from netlab.devices.router import Router

    return ["ipv6 unicast-routing"] if isinstance(device, Router) and device.ipv6_routing else []


def route_config_lines(router: Router) -> list[str]:
    lines = []
    for route in router.ipv6_routes:
        parts = [ios_text(route.network)]
        if route.interface is not None:
            parts.append(route.interface)
        if route.next_hop is not None:
            parts.append(ios_text(route.next_hop))
        if route.distance != 1:
            parts.append(str(route.distance))
        lines.append(f"ipv6 route {' '.join(parts)}")
    return lines


def ipconfig_lines(state: NetworkState, host: Host) -> list[str]:
    from netlab.network.ipv6 import gateway, global_addresses, is_on, link_local

    interface = next(iter(host.interfaces.values()), None)
    if interface is None or not is_on(interface):
        return []
    addresses = global_addresses(state, host, interface)
    found = gateway(state, host)
    rows = (
        ("IPv6 from", "SLAAC" if interface.ipv6_autoconfig else "manual configuration"),
        ("IPv6 Link-local", ios_text(link_local(host, interface))),  # type: ignore[arg-type]
        ("IPv6 Address", ", ".join(ios_text(a) for a in addresses) or "::"),
        ("IPv6 Gateway", ios_text(found[1]) if found else "::"),
    )
    return [f"   {label + ' ':.<24}: {value}" for label, value in rows]


# --- Registration -------------------------------------------------------------------


def router_specs() -> list[CommandSpec]:
    config, interface = ConfigMode.GLOBAL_CONFIG, ConfigMode.INTERFACE_CONFIG
    specs = [
        CommandSpec(name="ipv6 unicast-routing", mode=config, pattern=("ipv6", "u"),
                    description="Pass IPv6 packets on, and send router advertisements"),
        CommandSpec(name="no ipv6 unicast-routing", mode=config, pattern=("no", "ipv6", "u")),
        CommandSpec(name="ipv6 route", mode=config, pattern=("ipv6", "ro"),
                    argument="PREFIX/N [INTERFACE] [NEXT-HOP] [DISTANCE]", argument_max=5,
                    multi_validator=validate_route, description="Add a static IPv6 route"),
        CommandSpec(name="no ipv6 route", mode=config, pattern=("no", "ipv6", "ro"),
                    argument="PREFIX/N [INTERFACE] [NEXT-HOP] [DISTANCE]", argument_max=5,
                    multi_validator=validate_no_route),
        CommandSpec(name="ipv6 address", mode=interface, pattern=("ipv6", "ad"),
                    argument="X:X::X/N [eui-64]|FE80::X link-local", argument_max=2,
                    multi_validator=validate_interface_address,
                    description="Give the interface an IPv6 address"),
        CommandSpec(name="no ipv6 address", mode=interface, pattern=("no", "ipv6", "ad"),
                    argument="[ADDRESS]", argument_min=0, argument_max=2,
                    multi_validator=validate_no_interface_address),
        CommandSpec(name="ipv6 enable", mode=interface, pattern=("ipv6", "en"),
                    description="IPv6 with only a link-local address"),
        CommandSpec(name="no ipv6 enable", mode=interface, pattern=("no", "ipv6", "en")),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs += [
            CommandSpec(name="show ipv6 interface brief", mode=mode,
                        pattern=("sh", "ipv6", "in", "b"),
                        description="IPv6 addresses and state of every interface"),
            CommandSpec(name="show ipv6 route", mode=mode, pattern=("sh", "ipv6", "ro"),
                        description="The IPv6 routing table"),
        ]
    return specs


def host_specs() -> list[CommandSpec]:
    specs = []
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs += [
            CommandSpec(name="ipv6 address", mode=mode, pattern=("ipv6", "ad"),
                        argument="X:X::X/N|autoconfig", argument_max=2,
                        multi_validator=validate_host_address,
                        description="Set the IPv6 address, or learn one by SLAAC"),
            CommandSpec(name="no ipv6 address", mode=mode, pattern=("no", "ipv6", "ad")),
            CommandSpec(name="ipv6 default-gateway", mode=mode, pattern=("ipv6", "d"),
                        argument="X:X::X", multi_validator=validate_gateway,
                        description="The router to send other networks to; FE80:: works"),
        ]
    return specs


__all__ = [
    "Ipv6Mixin",
    "global_config_lines",
    "host_specs",
    "interface_config_lines",
    "ipconfig_lines",
    "ping6",
    "route_config_lines",
    "router_specs",
    "show_ipv6_interface_brief",
    "show_ipv6_route",
    "validate_ping_target",
]
