"""A device's connected networks and a router's routing table.

Worked out from configuration every time, so a route disappears when the
interface it depends on goes down, and comes back with it.
"""

from __future__ import annotations

from collections.abc import Iterator
from ipaddress import IPv4Address, IPv4Network

from netlab.devices.base import Device
from netlab.devices.interface import Interface
from netlab.devices.router import Router, StaticRoute
from netlab.network.ospf import OspfRoute, ospf_routes
from netlab.network.state import NetworkState

Route = StaticRoute | OspfRoute
Hop = tuple[Interface, IPv4Address | None]
"""Outgoing interface and next-hop address; ``None`` when directly connected."""


class _Unusable(Exception):
    """The chain of next hops ends at ``route``, which leads nowhere."""

    def __init__(self, route: StaticRoute) -> None:
        self.route = route


def connected_networks(
    state: NetworkState, device: Device
) -> Iterator[tuple[Interface, IPv4Network]]:
    """Every addressed interface that is up, with its network."""
    for name in device.interface_names:
        interface = device.get_interface(name)
        if interface.cidr is not None and state.interface_is_up(device.node_id, name):
            yield interface, IPv4Network(interface.cidr, strict=False)


def connected_interface(
    state: NetworkState, device: Device, address: IPv4Address
) -> Interface | None:
    """The interface whose network contains ``address``, most specific first."""
    matches = [
        (network.prefixlen, interface)
        for interface, network in connected_networks(state, device)
        if address in network
    ]
    return max(matches, key=lambda match: match[0])[1] if matches else None


def active_static_routes(state: NetworkState, router: Router) -> list[StaticRoute]:
    """The static routes in the routing table, in configured order."""
    return [r for r in routing_table(state, router) if isinstance(r, StaticRoute)]


def routing_table(state: NetworkState, router: Router) -> list[Route]:
    """Every static and OSPF route in use; static ones first, in configured order."""

    def has_default(other: Router) -> bool:
        """Whether ``other`` has a default route of its own to pass on."""
        own = _table(state, other, ospf_routes(state, other))
        return any(isinstance(r, StaticRoute) and r.network.prefixlen == 0 for r in own)

    return _table(state, router, ospf_routes(state, router, has_default))


def _table(state: NetworkState, router: Router, learned: list[OspfRoute]) -> list[Route]:
    """The best of the static and ``learned`` routes.

    A route is used only if its next hop can be reached, no connected network
    is the same, and no usable route to the same network has a lower
    administrative distance.
    """
    connected = {network for _interface, network in connected_networks(state, router)}
    candidates: list[Route] = [
        r for r in (*router.static_routes, *learned) if r.network not in connected
    ]
    while True:
        best: dict[IPv4Network, int] = {}
        for route in candidates:
            best[route.network] = min(route.distance, best.get(route.network, 255))
        table = [r for r in candidates if r.distance == best[r.network]]
        try:
            for route in table:
                _resolve(state, router, table, route, ())
        except _Unusable as unusable:
            # One at a time: without it, the others may resolve another way.
            candidates.remove(unusable.route)
        else:
            return table


def route_hops(state: NetworkState, router: Router, target: IPv4Address) -> list[Hop]:
    """Every equally good way ``router`` can send a packet for ``target``."""
    return _lookup(state, router, routing_table(state, router), target, None, ())


def _lookup(
    state: NetworkState,
    router: Router,
    table: list[Route],
    address: IPv4Address,
    asking: StaticRoute | None,
    seen: tuple[StaticRoute, ...],
) -> list[Hop]:
    """Longest-prefix match, following next hops to a connected interface."""
    routes = [route for route in table if address in route.network]
    longest = max((route.network.prefixlen for route in routes), default=-1)
    interface = connected_interface(state, router, address)
    if interface is not None and (interface.prefix_length or 0) >= longest:
        return [(interface, None)]
    if not routes:
        if asking is not None:
            raise _Unusable(asking)
        return []
    return [
        hop
        for route in routes
        if route.network.prefixlen == longest
        for hop in _resolve(state, router, table, route, seen)
    ]


def _resolve(
    state: NetworkState,
    router: Router,
    table: list[Route],
    route: Route,
    seen: tuple[StaticRoute, ...],
) -> list[Hop]:
    if isinstance(route, OspfRoute):  # its next hop is a neighbour
        return [(router.get_interface(route.interface), route.next_hop)]
    if route in seen:
        raise _Unusable(route)
    hops = _lookup(state, router, table, route.next_hop, route, (*seen, route))
    return [(interface, address or route.next_hop) for interface, address in hops]


__all__ = [
    "active_static_routes",
    "connected_interface",
    "connected_networks",
    "route_hops",
    "routing_table",
]
