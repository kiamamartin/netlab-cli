"""Which address a host gets when it asks for one by DHCP.

The request is a broadcast, so it reaches the routers in the host's own
network, and the nearest one that answers wins: a rogue server next to the
client gets in first, unless DHCP snooping drops its offer. A router answers
from a pool for that network, or passes the request on to its
``ip helper-address``. Like a real lease the result is remembered:
changing a pool does nothing for a host until it asks again.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from ipaddress import IPv4Address

from netlab.devices.acl import Packet
from netlab.devices.dhcp import DhcpBinding, DhcpPool
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.router import Router
from netlab.network.dhcp_snooping import dropped_by
from netlab.network.reachability import (
    _Blocked,
    _deliver,
    _filter,
    _label,
    _why_down,
)
from netlab.network.state import NetworkState
from netlab.network.switching import _segment, segment_paths

_CLIENT, _SERVER = 68, 67
_DISCOVER = Packet(
    IPv4Address("0.0.0.0"), IPv4Address("255.255.255.255"), "udp", _CLIENT, _SERVER
)


@dataclass(frozen=True)
class Offer:
    """An address a server is willing to give."""

    server: Router
    pool: DhcpPool
    address: IPv4Address


def request_address(state: NetworkState, host: Host, interface: Interface) -> bool:
    """Ask for an address and configure ``host`` with the answer.

    Without an answer the host is left without an address, as it gave up the
    old one to ask.
    """
    offer = _first_offer(state, host, interface)
    release_address(state, host)
    interface.clear_ip()
    host.uses_dhcp = True
    host.default_gateway = host.dns_server = None
    if isinstance(offer, str):
        return False
    binding = DhcpBinding(address=offer.address, client=host.node_id, pool=offer.pool.name)
    offer.server.dhcp_bindings = [*offer.server.dhcp_bindings, binding]
    assert offer.pool.network is not None
    interface.set_ip(offer.address, offer.pool.network.prefixlen)
    host.default_gateway = offer.pool.default_router
    host.dns_server = next(iter(offer.pool.dns_servers), None)
    return True


def release_address(state: NetworkState, host: Host) -> None:
    """Give a leased address back; a host with a static one is not changed."""
    if not host.uses_dhcp:
        return
    host.uses_dhcp = False
    host.default_gateway = host.dns_server = None
    for device in state.topology.devices.values():
        if isinstance(device, Router) and device.dhcp_bindings:
            device.dhcp_bindings = [b for b in device.dhcp_bindings if b.client != host.node_id]


def why_no_address(state: NetworkState, host: Host, interface: Interface) -> str | None:
    """What keeps ``host`` from getting an address, or ``None`` if nothing does."""
    offer = _first_offer(state, host, interface)
    return offer if isinstance(offer, str) else None


def answering_server(state: NetworkState, host: Host, interface: Interface) -> Router | str:
    """The server whose offer ``host`` would take now, or why none would come."""
    offer = _first_offer(state, host, interface)
    return offer if isinstance(offer, str) else offer.server


def leased_from(state: NetworkState, host: Host) -> Router | None:
    """The router that gave ``host`` its current lease."""
    return next(
        (
            device for device in state.topology.devices.values()
            if isinstance(device, Router)
            and any(b.client == host.node_id for b in device.dhcp_bindings)
        ),
        None,
    )


def _first_offer(state: NetworkState, host: Host, interface: Interface) -> Offer | str:
    """The first offer, or why there is none."""
    if not state.interface_is_up(host.node_id, interface.name):
        return _why_down(state, host, interface)
    reasons: list[str] = []
    servers = []
    for node_id, name in _segment(state, host, interface):
        router = state.device(node_id)
        port = router.get_interface(name)
        if not isinstance(router, Router) or port.ip_address is None:
            continue
        # The offer comes back the way it went: the switch ports it comes in on matter.
        way = segment_paths(state, router, port).get((host.node_id, interface.name), ())
        servers.append((len(way), node_id, router, port, way))
    # The nearest server answers first, as a rogue one next to the client does.
    for _distance, _name, router, port, way in sorted(servers, key=lambda s: s[:2]):
        try:
            _filter(router, port, "in", _DISCOVER)
        except _Blocked as blocked:
            reasons.append(str(blocked))
            continue
        for answer in _answers(state, host, router, port):
            if isinstance(answer, Offer):
                dropped = dropped_by(state, way, answer.server.node_id)
                if dropped is None:
                    return answer
                answer = dropped
            reasons.append(answer)
    snooped = [reason for reason in reasons if reason.startswith("DHCP snooping")]
    if snooped and len(snooped) == len(reasons):
        return "; ".join(snooped)  # every offer dropped: the real server's too
    if reasons:
        return reasons[0]
    return (
        f"no router interface with an address hears {host.node_id}; "
        "check the VLANs, the trunk and the router interface"
    )


def _answers(
    state: NetworkState, host: Host, router: Router, port: Interface
) -> Iterator[Offer | str]:
    """What ``router`` and the servers it relays to say to a request on ``port``."""
    relay = port.ip_address
    assert relay is not None
    if _pool_for(router, relay) is not None:
        yield _offer(state, host, router, relay)
    elif not port.helper_addresses:
        yield (
            f"{router.node_id} has no DHCP pool for the network of {relay}, "
            f"and no ip helper-address on {port.short_name}"
        )
    for helper in port.helper_addresses:
        try:
            server = _deliver(state, router, Packet(relay, helper, "udp", _SERVER, _SERVER))
            back = _deliver(
                state, server, Packet(helper, relay, "udp", _SERVER, _SERVER, is_reply=True)
            )
        except _Blocked as blocked:
            yield f"the helper address on {_label(router, port)} gives no answer: {blocked}"
            continue
        if not isinstance(server, Router) or back is not router:
            yield f"the helper address on {_label(router, port)}, {helper}, is no DHCP server"
            continue
        yield _offer(state, host, server, relay)


def _pool_for(router: Router, address: IPv4Address) -> DhcpPool | None:
    """The most specific pool for the network ``address`` is in."""
    pools = [
        (pool.network.prefixlen, pool)
        for pool in router.dhcp_pools.values()
        if pool.network is not None and address in pool.network
    ]
    return max(pools, key=lambda match: match[0])[1] if pools else None


def _offer(state: NetworkState, host: Host, server: Router, relay: IPv4Address) -> Offer | str:
    pool = _pool_for(server, relay)
    if pool is None:
        return f"{server.node_id} has no DHCP pool for the network of {relay}"
    assert pool.network is not None
    # A real server pings an address first, so one that is in use is skipped.
    taken = {
        interface.ip_address
        for device in state.topology.devices.values()
        if device is not host
        for interface in device.interfaces.values()
    } | {b.address for b in server.dhcp_bindings if b.client != host.node_id}

    def free(address: IPv4Address) -> bool:
        return address not in taken and not any(
            excluded.first <= address <= excluded.last for excluded in server.dhcp_excluded
        )

    previous = [
        b.address
        for b in server.dhcp_bindings
        if b.client == host.node_id and b.address in pool.network and free(b.address)
    ]
    address = next(iter(previous), None) or _first_free(server, pool, taken)
    if address is None:
        return f"pool {pool.name} on {server.node_id} has no free address"
    return Offer(server, pool, address)


def _first_free(
    server: Router, pool: DhcpPool, taken: set[IPv4Address | None]
) -> IPv4Address | None:
    """The lowest free address; jumps over excluded ranges, which can be huge."""
    assert pool.network is not None
    address = int(pool.network.network_address) + 1
    last = int(pool.network.broadcast_address) - 1
    while address <= last:
        candidate = IPv4Address(address)
        ends = [int(e.last) for e in server.dhcp_excluded if e.first <= candidate <= e.last]
        if ends:
            address = max(ends) + 1
        elif candidate in taken:
            address += 1
        else:
            return candidate
    return None


__all__ = [
    "answering_server",
    "leased_from",
    "release_address",
    "request_address",
    "why_no_address",
]
