"""Where IPv6 goes: addresses in use, the routing table and ping.

Simpler than IPv4: no address translation, access lists or dynamic routing.
Frames cross switches exactly as IPv4 ones do, so VLANs, trunks and pulled
cables work the same. Everything is worked out from the configuration each
time, like the IPv4 side.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv6Address, IPv6Interface, IPv6Network

from netlab.devices.base import Device
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.ipv6 import LINK_LOCAL, Ipv6Route, eui64, ios_text
from netlab.devices.router import Router
from netlab.network.state import NetworkState
from netlab.network.switching import _segment

_LINK_LOCAL_PREFIX = IPv6Network("fe80::/64")


class Unreachable(Exception):
    """Why a packet gets nowhere; the message names the first obstacle."""


# --- Addresses --------------------------------------------------------------------


def is_on(interface: Interface) -> bool:
    """Whether IPv6 is on: any address, ``ipv6 enable`` or SLAAC turns it on."""
    return bool(
        interface.ipv6_addresses
        or interface.ipv6_link_local
        or interface.ipv6_enabled
        or interface.ipv6_autoconfig
    )


def link_local(device: Device, interface: Interface) -> IPv6Address | None:
    """The link-local address: typed in, or made from the hardware address."""
    if not is_on(interface):
        return None
    if interface.ipv6_link_local is not None:
        return interface.ipv6_link_local
    return eui64(_LINK_LOCAL_PREFIX, device.mac_address(interface.name))


def advertisers(
    state: NetworkState, device: Device, interface: Interface
) -> list[tuple[Router, Interface]]:
    """Routers that send router advertisements onto the link of ``interface``.

    A router advertises only with ``ipv6 unicast-routing``, and only on an
    interface that is up and has IPv6 on.
    """
    if not state.interface_is_up(device.node_id, interface.name):
        return []
    found = []
    for node_id, name in sorted(_segment(state, device, interface)):
        other = state.device(node_id)
        port = other.get_interface(name)
        if (
            isinstance(other, Router)
            and other.ipv6_routing
            and is_on(port)
            and state.interface_is_up(node_id, name)
        ):
            found.append((other, port))
    return found


def slaac_prefixes(state: NetworkState, device: Device, interface: Interface) -> list[IPv6Network]:
    """The /64 prefixes routers on the link advertise, for SLAAC."""
    prefixes: list[IPv6Network] = []
    for _router, port in advertisers(state, device, interface):
        for configured in port.ipv6_addresses:
            network = configured.address.network
            if network.prefixlen == 64 and network not in prefixes:
                prefixes.append(network)
    return prefixes


def global_addresses(
    state: NetworkState, device: Device, interface: Interface
) -> list[IPv6Interface]:
    """Typed-in addresses, then those a host made by SLAAC."""
    addresses = [configured.address for configured in interface.ipv6_addresses]
    if isinstance(device, Host) and interface.ipv6_autoconfig:
        mac = device.mac_address(interface.name)
        for prefix in slaac_prefixes(state, device, interface):
            learned = IPv6Interface(f"{eui64(prefix, mac)}/64")
            if learned not in addresses:
                addresses.append(learned)
    return addresses


def gateway(state: NetworkState, host: Host) -> tuple[Interface, IPv6Address] | None:
    """The host's default gateway: typed in, or the first router that advertises."""
    for interface in host.interfaces.values():
        if not is_on(interface):
            continue
        if host.ipv6_gateway is not None:
            return interface, host.ipv6_gateway
        if interface.ipv6_autoconfig:
            for router, port in advertisers(state, host, interface):
                address = link_local(router, port)
                assert address is not None  # IPv6 is on there
                return interface, address
    return None


def connected(state: NetworkState, device: Device) -> list[tuple[Interface, IPv6Interface]]:
    """Every global address on an interface that is up."""
    return [
        (interface, address)
        for interface in device.interfaces.values()
        if state.interface_is_up(device.node_id, interface.name)
        for address in global_addresses(state, device, interface)
    ]


def owns(state: NetworkState, device: Device, address: IPv6Address) -> bool:
    for interface in device.interfaces.values():
        if not state.interface_is_up(device.node_id, interface.name):
            continue
        if address == link_local(device, interface) or any(
            a.ip == address for a in global_addresses(state, device, interface)
        ):
            return True
    return False


def owner(state: NetworkState, address: IPv6Address) -> Device | None:
    """The device with this global address, if one has it."""
    return next(
        (device for device in state.topology.devices.values() if owns(state, device, address)),
        None,
    )


def first_global(state: NetworkState, device: Device) -> IPv6Address | None:
    """The address a ping to ``device`` is aimed at."""
    return next((address.ip for _interface, address in connected(state, device)), None)


# --- Routing table ------------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    """A line of ``show ipv6 route``."""

    code: str  # C connected, L local, S static
    network: IPv6Network
    interface: str | None
    next_hop: IPv6Address | None = None
    distance: int = 0


def routing_table(state: NetworkState, router: Router) -> list[Route]:
    """Connected and local routes, and the static routes that can be used."""
    table: list[Route] = []
    for interface, address in connected(state, router):
        network = address.network
        if not any(r.network == network for r in table):
            table.append(Route("C", network, interface.name))
        table.append(Route("L", IPv6Network(address.ip), interface.name))
    connected_networks = {r.network for r in table}
    statics = [
        r for r in router.ipv6_routes if r.network not in connected_networks
        and _static_usable(state, router, r, table, ())
    ]
    best: dict[IPv6Network, int] = {}
    for route in statics:
        best[route.network] = min(route.distance, best.get(route.network, 255))
    table += [
        Route("S", r.network, r.interface, r.next_hop, r.distance)
        for r in statics if r.distance == best[r.network]
    ]
    return table


def _static_usable(
    state: NetworkState,
    router: Router,
    route: Ipv6Route,
    table: list[Route],
    seen: tuple[Ipv6Route, ...],
) -> bool:
    """An exit interface must be up; a next hop alone must be reachable some other way."""
    if route.interface is not None:
        if route.interface not in router.interfaces:
            return False
        port = router.get_interface(route.interface)
        return is_on(port) and state.interface_is_up(router.node_id, port.name)
    assert route.next_hop is not None
    if any(route.next_hop in r.network for r in table if r.code == "C"):
        return True
    seen = (*seen, route)
    return any(
        other not in seen
        and route.next_hop in other.network
        and _static_usable(state, router, other, table, seen)
        for other in router.ipv6_routes
    )


def _router_hops(
    state: NetworkState, router: Router, target: IPv6Address, depth: int = 0
) -> list[tuple[Interface, IPv6Address]]:
    """Longest match; a next hop alone is looked up again to find its interface."""
    table = routing_table(state, router)
    routes = [r for r in table if r.code != "L" and target in r.network]
    if not routes or depth > 8:
        return []
    longest = max(r.network.prefixlen for r in routes)
    hops: list[tuple[Interface, IPv6Address]] = []
    for route in (r for r in routes if r.network.prefixlen == longest):
        if route.code == "C":
            hops.append((router.get_interface(str(route.interface)), target))
        elif route.interface is not None:
            hops.append((router.get_interface(route.interface), route.next_hop or target))
        else:
            assert route.next_hop is not None
            for interface, _address in _router_hops(state, router, route.next_hop, depth + 1):
                hops.append((interface, route.next_hop))
    return hops


# --- Ping ---------------------------------------------------------------------------


def why_unreachable(state: NetworkState, source: str, target: IPv6Address) -> str | None:
    """What stops a ping from ``source`` to ``target`` and back, or ``None``."""
    device = state.device(source)
    try:
        sent_from, answering = _walk(state, device, target, None, ())
        if answering is device:
            return None
        back = _walk(state, answering, sent_from, target, ())[1]
    except Unreachable as unreachable:
        return str(unreachable)
    if back is not device:
        return f"{back.node_id} and {device.node_id} both have the address {ios_text(sent_from)}"
    return None


def can_ping(state: NetworkState, source: str, target: IPv6Address) -> bool:
    return why_unreachable(state, source, target) is None


def _walk(
    state: NetworkState,
    device: Device,
    target: IPv6Address,
    source: IPv6Address | None,
    visited: tuple[str, ...],
) -> tuple[IPv6Address, Device]:
    """Follow a packet to ``target``: the source address it carries, and who gets it."""
    if owns(state, device, target):
        return source or target, device
    if device.node_id in visited:
        raise Unreachable(f"IPv6 packets for {ios_text(target)} go round in a loop")
    if visited and not isinstance(device, Router):
        raise Unreachable(f"{device.node_id} is not a router, so it cannot pass packets on")
    if visited and isinstance(device, Router) and not device.ipv6_routing:
        raise Unreachable(
            f"{device.node_id} does not pass IPv6 packets on: ipv6 unicast-routing is off"
        )
    reached: list[tuple[IPv6Address, Device]] = []
    for interface, next_hop in _next_hops(state, device, target):
        sending = source or _source_address(state, device, interface, target)
        neighbour = _on_link(state, device, interface, next_hop, target)
        reached.append(_walk(state, neighbour, target, sending, (*visited, device.node_id)))
    if len({device.node_id for _source, device in reached}) > 1:
        raise Unreachable(f"more than one device has the address {ios_text(target)}")
    return reached[0]


def _next_hops(
    state: NetworkState, device: Device, target: IPv6Address
) -> list[tuple[Interface, IPv6Address]]:
    if isinstance(device, Router):
        hops = _router_hops(state, device, target)
        if not hops:
            raise Unreachable(f"{device.node_id} has no IPv6 route to {ios_text(target)}")
        return hops
    for interface, address in connected(state, device):
        if target in address.network:
            return [(interface, target)]
    if isinstance(device, Host):
        found = gateway(state, device)
        if found is not None:
            return [found]
        raise Unreachable(_why_no_gateway(state, device))
    raise Unreachable(f"{device.node_id} has no IPv6 address")


def _source_address(
    state: NetworkState, device: Device, interface: Interface, target: IPv6Address
) -> IPv6Address:
    """A global address of the interface it leaves from, one in the same network first."""
    own = global_addresses(state, device, interface)
    for address in own:
        if target in address.network:
            return address.ip
    if own:
        return own[0].ip
    # IOS falls back on another interface's address; so does a host.
    other = first_global(state, device)
    if other is None:
        raise Unreachable(f"{device.node_id} has no global IPv6 address to send from")
    return other


def _on_link(
    state: NetworkState,
    device: Device,
    interface: Interface,
    next_hop: IPv6Address,
    target: IPv6Address,
) -> Device:
    """The device on the link of ``interface`` that has ``next_hop``."""
    where = f"{device.node_id} {interface.short_name}"
    if not state.interface_is_up(device.node_id, interface.name):
        raise Unreachable(f"{where} is down")
    if not is_on(interface):
        raise Unreachable(f"{where} has IPv6 off")
    owners = []
    for node_id, name in _segment(state, device, interface):
        other = state.device(node_id)
        port = other.get_interface(name)
        if not state.interface_is_up(node_id, name):
            continue
        if next_hop == link_local(other, port) or any(
            a.ip == next_hop for a in global_addresses(state, other, port)
        ):
            owners.append(other)
    if len(owners) > 1:
        raise Unreachable(f"more than one device on the link of {where} has {ios_text(next_hop)}")
    if not owners:
        role = ""
        if next_hop != target:
            role = ", the gateway" if isinstance(device, Host) else ", the next hop"
        raise Unreachable(f"no device on the link of {where} has {ios_text(next_hop)}{role}")
    return owners[0]


def _why_no_gateway(state: NetworkState, host: Host) -> str:
    interface = next((i for i in host.interfaces.values() if is_on(i)), None)
    if interface is None:
        return f"{host.node_id} has IPv6 off"
    if interface.ipv6_autoconfig:
        return (
            f"{host.node_id} learned no gateway: no router on its link sends router "
            "advertisements (a router needs ipv6 unicast-routing)"
        )
    return f"{host.node_id} has no IPv6 default gateway"


def is_link_local(address: IPv6Address) -> bool:
    return address in LINK_LOCAL


__all__ = [
    "Route",
    "Unreachable",
    "advertisers",
    "can_ping",
    "connected",
    "first_global",
    "gateway",
    "global_addresses",
    "is_link_local",
    "is_on",
    "link_local",
    "owner",
    "owns",
    "routing_table",
    "slaac_prefixes",
    "why_unreachable",
]
