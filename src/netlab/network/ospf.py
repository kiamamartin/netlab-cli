"""OSPF: who is a neighbour of whom, and the routes that follow from it.

Worked out from configuration every time, like the rest of the network: there
are no timers, so the network has always converged.

Areas: a router in the backbone, area 0, and another area is an area border
router (ABR). It tells each of its areas about the networks of the others, and
an area that does not touch area 0 hears nothing from outside. Not modelled:
virtual links, stub areas, summarising ranges, hello timers, authentication,
priorities and changing the reference bandwidth.
"""

from __future__ import annotations

import heapq
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network

from netlab.devices.acl import Packet
from netlab.devices.interface import Interface
from netlab.devices.router import Router
from netlab.network.state import NetworkState
from netlab.network.switching import _segment

_ALL_ROUTERS = IPv4Address("224.0.0.5")
DISTANCE = 110


@dataclass(frozen=True)
class OspfRoute:
    """A learned route; equally good paths are separate routes."""

    network: IPv4Network
    next_hop: IPv4Address
    interface: str
    metric: int
    external: bool = False
    distance: int = DISTANCE
    inter_area: bool = False  # from another area, through an area border router


@dataclass(frozen=True)
class Neighbor:
    """A router on the other side of ``interface``."""

    interface: Interface
    area: int
    router: Router
    remote: Interface


def interface_cost(interface: Interface) -> int:
    """100 Mbit/s divided by the speed, and never below 1."""
    if interface.ospf_cost is not None:
        return interface.ospf_cost
    slow = {"Ethernet": 10, "Serial": 64}
    return next((cost for kind, cost in slow.items() if interface.name.startswith(kind)), 1)


def router_id(state: NetworkState, router: Router) -> IPv4Address | None:
    """Configured, or else the highest loopback address, or the highest address."""
    if router.ospf is not None and router.ospf.router_id is not None:
        return router.ospf.router_id
    addresses = [
        (interface.name.startswith("Loopback"), interface.ip_address)
        for interface in _up_interfaces(state, router)
        if interface.ip_address is not None
    ]
    return max(addresses)[1] if addresses else None


def ospf_interfaces(state: NetworkState, router: Router) -> list[tuple[Interface, int]]:
    """The interfaces that take part, with their area. Passive ones are included."""
    if router.ospf is None:
        return []
    found = []
    for interface in _up_interfaces(state, router):
        assert interface.ip_address is not None
        area = router.ospf.area_of(interface.ip_address)
        if area is not None:
            found.append((interface, area))
    return found


def neighbors(state: NetworkState, router: Router) -> list[Neighbor]:
    """Every router this one exchanges routes with, in interface order."""
    return [
        Neighbor(interface, area, other, remote)
        for interface, area in ospf_interfaces(state, router)
        for other, remote in _routers_on(state, router, interface)
        if _mismatch(state, router, interface, other, remote) is None
    ]


def designated(state: NetworkState, router: Router, interface: Interface) -> list[IPv4Address]:
    """Router IDs on the segment, highest first: the DR, the BDR and the others.

    On real routers the first to start keeps the role; here the highest wins.
    """
    ids = {router_id(state, router)} | {
        router_id(state, n.router)
        for n in neighbors(state, router)
        if n.interface.name == interface.name
    }
    return sorted((i for i in ids if i is not None), reverse=True)


def ospf_routes(
    state: NetworkState,
    router: Router,
    has_default: Callable[[Router], bool] = lambda router: False,
) -> list[OspfRoute]:
    """Shortest paths from ``router`` to every network OSPF tells it about.

    Networks of its own areas come first (O), whatever the cost; networks of
    other areas (O IA) come through area border routers. ``has_default`` tells
    whether a router that should pass on its default route has one.
    """
    intra: dict[IPv4Network, tuple[int, _Hops]] = {}
    for area in _areas(state, router):
        for network, (cost, hops) in _intra(state, router, area).items():
            if hops:
                _offer(intra, network, cost, hops)
    inter: dict[IPv4Network, tuple[int, _Hops]] = {}
    borders: dict[str, tuple[int, _Hops]] = {}  # ABRs this router learns from
    for area in _summary_areas(state, router):
        for other, (distance, hops) in _shortest_paths(state, router, area):
            if not is_area_border(state, other):
                continue
            _offer(borders, other.node_id, distance, hops)  # type: ignore[arg-type]
            for network, cost in _summaries(state, other, area).items():
                _offer(inter, network, distance + cost, hops)
    default: dict[IPv4Network, tuple[int, _Hops]] = {}
    shared = set(_areas(state, router))
    for other in _ospf_routers(state):
        process = other.ospf
        assert process is not None
        if other is router or not (
            process.default_originate and (process.default_always or has_default(other))
        ):
            continue
        if shared & set(_areas(state, other)):
            for area in shared & set(_areas(state, other)):
                for found, (distance, hops) in _shortest_paths(state, router, area):
                    if found is other:
                        _offer(default, _DEFAULT, distance, hops)
        elif other.node_id in _connected_to(state, router):
            for distance, hops in borders.values():  # on through an area border router
                _offer(default, _DEFAULT, distance, hops)
    routes = [
        OspfRoute(network, next_hop, interface, cost)
        for network, (cost, hops) in sorted(intra.items())
        for next_hop, interface in sorted(hops)
    ]
    routes += [
        OspfRoute(network, next_hop, interface, cost, inter_area=True)
        for network, (cost, hops) in sorted(inter.items())
        if network not in intra and network not in _own_networks(state, router)
        for next_hop, interface in sorted(hops)
    ]
    routes += [
        OspfRoute(network, next_hop, interface, 1, external=True)
        for network, (_cost, hops) in default.items()
        for next_hop, interface in sorted(hops)
    ]
    return routes


_DEFAULT = IPv4Network("0.0.0.0/0")
_Hops = set[tuple[IPv4Address, str]]


def _offer(best: dict, key: object, cost: int, hops: _Hops) -> None:
    """Keep the cheapest way to ``key``; equal ones are all kept."""
    known = best.get(key)
    if known is None or cost < known[0]:
        best[key] = (cost, set(hops))
    elif cost == known[0]:
        known[1].update(hops)


def _areas(state: NetworkState, router: Router) -> list[int]:
    return sorted({area for _interface, area in ospf_interfaces(state, router)})


def is_area_border(state: NetworkState, router: Router) -> bool:
    """An area border router: in the backbone, area 0, and in another area."""
    areas = _areas(state, router)
    return 0 in areas and len(areas) > 1


def _summary_areas(state: NetworkState, router: Router) -> list[int]:
    """Where ``router`` takes summaries from: an ABR only from the backbone."""
    return [0] if is_area_border(state, router) else _areas(state, router)


def _ospf_routers(state: NetworkState) -> list[Router]:
    return [
        device for device in state.topology.devices.values()
        if isinstance(device, Router) and device.ospf is not None
    ]


def _own_networks(state: NetworkState, router: Router) -> set[IPv4Network]:
    return {_advertised(interface) for interface, _area in ospf_interfaces(state, router)}


def _intra(state: NetworkState, router: Router, area: int) -> dict[IPv4Network, tuple[int, _Hops]]:
    """The networks of ``area`` and what they cost from ``router``; its own have no hops."""
    found: dict[IPv4Network, tuple[int, _Hops]] = {}
    for interface, its_area in ospf_interfaces(state, router):
        if its_area == area:
            _offer(found, _advertised(interface), interface_cost(interface), set())
    for other, (distance, hops) in _shortest_paths(state, router, area):
        for interface, its_area in ospf_interfaces(state, other):
            if its_area == area:
                _offer(found, _advertised(interface), distance + interface_cost(interface), hops)
    return found


def _summaries(state: NetworkState, border: Router, area: int) -> dict[IPv4Network, int]:
    """What area border router ``border`` tells ``area`` about, with its cost to each.

    The networks of its other areas; and, into an area other than the backbone,
    what it heard over the backbone from other area border routers.
    """
    told: dict[IPv4Network, int] = {}
    mine: set[IPv4Network] = set()
    for other_area in _areas(state, border):
        networks = _intra(state, border, other_area)
        mine |= set(networks)
        if other_area != area:
            for network, (cost, _hops) in networks.items():
                told[network] = min(cost, told.get(network, cost))
    if area != 0:
        for other, (distance, _hops) in _shortest_paths(state, border, 0):
            if not is_area_border(state, other):
                continue
            for network, cost in _summaries(state, other, 0).items():
                if network not in mine:
                    told[network] = min(distance + cost, told.get(network, distance + cost))
    return told


def why_not_neighbors(state: NetworkState, router: Router, other: Router) -> str | None:
    """What keeps two routers from being neighbours, or ``None`` if they are."""
    reasons = []
    for interface in _up_interfaces(state, router):
        for found, remote in _routers_on(state, router, interface):
            if found is other:
                reason = _mismatch(state, router, interface, other, remote)
                if reason is None:
                    return None
                reasons.append(reason)
    if reasons:
        return reasons[0]
    return f"{router.node_id} and {other.node_id} have no working link with addresses"


def why_no_ospf_route(state: NetworkState, router: Router, target: IPv4Address) -> str | None:
    """Why OSPF does not bring ``router`` a route to ``target``.

    ``None`` if nobody uses OSPF, or if OSPF is not what is missing.
    """
    routers = [d for d in state.topology.devices.values() if isinstance(d, Router)]
    if all(r.ospf is None for r in routers):
        return None
    homes = [
        (r, interface)
        for r in routers
        for interface in _up_interfaces(state, r)
        if target in IPv4Network(str(interface.cidr), strict=False)
    ]
    reached = _connected_to(state, router)
    for home, interface in homes:
        if home.node_id in reached and home.ospf is not None:
            assert interface.ip_address is not None
            if home.ospf.area_of(interface.ip_address) is None:
                return _not_covered(home, interface)
    areas = {area for _interface, area in ospf_interfaces(state, router)}
    for home, interface in homes:
        if home.node_id in reached and home.ospf is not None:
            assert interface.ip_address is not None
            area = home.ospf.area_of(interface.ip_address)
            if area is None or area in areas:
                continue
            if not _touches_backbone(state, area, reached):
                return (
                    f"{_label(home, interface)} is in area {area}, which does not touch "
                    f"area 0: no router is in both, so its networks stay in area {area}"
                )
            alone = [a for a in areas if not _touches_backbone(state, a, reached)]
            if alone and 0 not in areas:
                return (
                    f"{router.node_id} is in area {alone[0]}, which does not touch area 0: "
                    "no router is in both, so it hears nothing from other areas"
                )
    beyond = {name for home, _interface in homes for name in _connected_to(state, home)}
    gaps = [
        (other.node_id not in beyond, r is not router, r.node_id, other.node_id, reason)
        for r in routers
        if r.node_id in reached
        for interface in _up_interfaces(state, r)
        for other, remote in _routers_on(state, r, interface)
        if other.node_id not in reached
        and (_takes_part(r, interface) or _takes_part(other, remote))
        and (reason := _mismatch(state, r, interface, other, remote)) is not None
    ]
    gap = min(gaps) if homes and gaps else None
    if gap is None or gap[0]:  # no gap right in front of the target
        for r in routers:
            if r is not router and r.node_id in reached and _keeps_default(state, r):
                return (
                    f"{r.node_id} has a default route, but does not pass it on by OSPF "
                    "(default-information originate)"
                )
    if gap is None:
        return None
    _beyond, _elsewhere, here, there, reason = gap
    return f"{here} and {there} are not OSPF neighbours: {reason}"


# --- Details ----------------------------------------------------------------------


def _touches_backbone(state: NetworkState, area: int, reached: set[str]) -> bool:
    """Whether a router of ``reached`` is in both ``area`` and area 0."""
    return area == 0 or any(
        r.node_id in reached and {0, area} <= set(_areas(state, r)) for r in _ospf_routers(state)
    )


def _up_interfaces(state: NetworkState, router: Router) -> Iterator[Interface]:
    for name in router.interface_names:
        interface = router.get_interface(name)
        if interface.ip_address is not None and state.interface_is_up(router.node_id, name):
            yield interface


def _routers_on(
    state: NetworkState, router: Router, interface: Interface
) -> list[tuple[Router, Interface]]:
    """Routers with an address that hear what ``router`` sends from ``interface``."""
    if interface.is_virtual:
        return []
    found = []
    for node_id, name in sorted(_segment(state, router, interface)):
        device = state.device(node_id)
        remote = device.get_interface(name)
        if isinstance(device, Router) and device is not router and remote.ip_address is not None:
            found.append((device, remote))
    return found


def _mismatch(
    state: NetworkState, router: Router, interface: Interface, other: Router, remote: Interface
) -> str | None:
    """Why two routers on one segment do not become neighbours."""
    sides = ((router, interface), (other, remote))
    areas = []
    for device, port in sides:
        if device.ospf is None:
            return f"{device.node_id} does not run OSPF"
        assert port.ip_address is not None
        area = device.ospf.area_of(port.ip_address)
        if area is None:
            return _not_covered(device, port)
        areas.append(area)
    for device, port in sides:
        assert device.ospf is not None
        if port.name in device.ospf.passive:
            return f"{_label(device, port)} is a passive interface"
    if areas[0] != areas[1]:
        return (
            f"{_label(router, interface)} is in area {areas[0]}, "
            f"but {_label(other, remote)} is in area {areas[1]}"
        )
    networks = [IPv4Network(str(port.cidr), strict=False) for _device, port in sides]
    if networks[0] != networks[1]:
        return (
            f"{_label(router, interface)} ({interface.cidr}) and {_label(other, remote)} "
            f"({remote.cidr}) do not share a network"
        )
    identity = router_id(state, router)
    if identity == router_id(state, other):
        return f"both have the router ID {identity}"
    for (_sender, out), (receiver, into) in (sides, sides[::-1]):
        name = into.access_group_in
        access_list = receiver.access_lists.get(name or "")
        if access_list is None or not access_list.filters:
            continue
        assert out.ip_address is not None
        entry = access_list.deciding_entry(Packet(out.ip_address, _ALL_ROUTERS, "ospf"))
        if entry is None or entry.action == "deny":
            return f"access list {name} (in on {_label(receiver, into)}) stops OSPF"
    return None


def _takes_part(router: Router, interface: Interface) -> bool:
    """Whether OSPF is meant to run here. On a line to a provider, neither side does."""
    address = interface.ip_address
    return (
        router.ospf is not None
        and address is not None
        and router.ospf.area_of(address) is not None
    )


def _keeps_default(state: NetworkState, router: Router) -> bool:
    """Whether ``router`` has a usable default route that its neighbours never hear of."""
    if router.ospf is None or router.ospf.default_originate:
        return False
    return any(
        route.network.prefixlen == 0
        and route.next_hop in IPv4Network(str(interface.cidr), strict=False)
        for route in router.static_routes
        for interface in _up_interfaces(state, router)
    )


def _not_covered(router: Router, interface: Interface) -> str:
    return f"no network statement on {router.node_id} covers {interface.short_name}"


def _label(router: Router, interface: Interface) -> str:
    return f"{router.node_id} {interface.short_name}"


def _advertised(interface: Interface) -> IPv4Network:
    """A loopback is advertised as a single address, whatever its mask."""
    if interface.name.startswith("Loopback"):
        return IPv4Network(f"{interface.ip_address}/32")
    return IPv4Network(str(interface.cidr), strict=False)


def _connected_to(state: NetworkState, router: Router) -> set[str]:
    """``router`` and everyone it hears about, directly or through others."""
    found, waiting = {router.node_id}, [router]
    while waiting:
        for neighbor in neighbors(state, waiting.pop()):
            if neighbor.router.node_id not in found:
                found.add(neighbor.router.node_id)
                waiting.append(neighbor.router)
    return found


_Paths = dict[str, tuple[int, set[tuple[IPv4Address, str]]]]


def _shortest_paths(
    state: NetworkState, router: Router, area: int
) -> list[tuple[Router, tuple[int, set[tuple[IPv4Address, str]]]]]:
    """Cost and first hops to every other router of ``area`` (Dijkstra)."""
    known: _Paths = {router.node_id: (0, set())}
    queue = [(0, router.node_id)]
    done: list[str] = []
    while queue:
        distance, node_id = heapq.heappop(queue)
        if node_id in done:
            continue
        done.append(node_id)
        here = state.device(node_id)
        assert isinstance(here, Router)
        for neighbor in neighbors(state, here):
            if neighbor.area != area:
                continue
            assert neighbor.remote.ip_address is not None
            first = known[node_id][1] or {(neighbor.remote.ip_address, neighbor.interface.name)}
            cost = distance + interface_cost(neighbor.interface)
            name = neighbor.router.node_id
            if name not in known or cost < known[name][0]:
                known[name] = (cost, set(first))
                heapq.heappush(queue, (cost, name))
            elif cost == known[name][0]:
                known[name][1].update(first)
    paths = []
    for node_id in done[1:]:
        device = state.device(node_id)
        assert isinstance(device, Router)
        paths.append((device, known[node_id]))
    return paths


__all__ = [
    "Neighbor",
    "OspfRoute",
    "designated",
    "interface_cost",
    "is_area_border",
    "neighbors",
    "ospf_interfaces",
    "ospf_routes",
    "router_id",
    "why_no_ospf_route",
    "why_not_neighbors",
]
