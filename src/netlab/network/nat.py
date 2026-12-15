"""Address translation between ``ip nat inside`` and ``ip nat outside``.

Like the rest of the network it follows from configuration alone. A pool
without ``overload`` therefore has to be large enough for every host that may
use it: the hosts get its addresses in order, whoever sends first.
"""

from __future__ import annotations

from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network

from netlab.devices.acl import Packet
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.nat import NatFlow, NatRule
from netlab.devices.router import Router
from netlab.network.routing import route_hops
from netlab.network.state import NetworkState

MAX_FLOWS = 100
_FIRST_PORT = {"icmp": 1}  # the identifier of a ping; other protocols use ports
_CLIENT_PORT = 49152


class NoAddressLeft(Exception):
    """The pool is used up, so the router drops the packet."""


def translate_source(state: NetworkState, router: Router, packet: Packet) -> IPv4Address | None:
    """The outside address for a packet going out, or ``None`` to leave it alone."""
    for static in router.nat.static:
        if static.local == packet.source:
            return static.outside
    rule = _rule_for(router, packet)
    if rule is None:
        return None
    if rule.interface is not None:
        interface = router.interfaces.get(rule.interface)
        return interface.ip_address if interface is not None else None
    pool = router.nat.pool(rule.pool)
    if pool is None:
        return None
    if rule.overload:
        return pool.first
    users = [a for a in _inside_hosts(state, router) if _uses(router, rule, packet, a)]
    if packet.source not in users:
        users = sorted([*users, packet.source])
    taken = {static.outside for static in router.nat.static}
    number = int(pool.first)
    for user in users:
        while IPv4Address(number) in taken:
            number += 1
        if number > int(pool.last):
            raise NoAddressLeft(
                f"pool {pool.name} on {router.node_id} has no address left for {packet.source}"
            )
        if user == packet.source:
            return IPv4Address(number)
        number += 1
    raise AssertionError("the sender is one of the users")  # pragma: no cover


def static_local(router: Router, address: IPv4Address) -> IPv4Address | None:
    """The inside address behind a static outside address."""
    return next((s.local for s in router.nat.static if s.outside == address), None)


def is_translated_address(router: Router, address: IPv4Address) -> bool:
    """Whether ``router`` uses ``address`` for translation, besides its own ones."""
    return static_local(router, address) is not None or any(
        address in pool
        for rule in router.nat.rules
        if (pool := router.nat.pool(rule.pool)) is not None
    )


def answers_for(router: Router, interface: Interface, address: IPv4Address) -> bool:
    """Whether the router answers for a translation address on this network."""
    return (
        interface.nat == "outside"
        and interface.cidr is not None
        and address in IPv4Network(str(interface.cidr), strict=False)
        and is_translated_address(router, address)
    )


def why_untranslated(
    router: Router, arrived: Interface, leaving: Interface, packet: Packet
) -> str | None:
    """Why a packet passes through without translation, if NAT is set up at all."""
    nat = router.nat
    marked = any(i.nat is not None for i in router.interfaces.values())
    if not (marked or nat.static or nat.rules):
        return None
    name = router.node_id
    if arrived.nat != "inside":
        return f"{name} {arrived.short_name} is not marked ip nat inside"
    if leaving.nat != "outside":
        return f"{name} {leaving.short_name} is not marked ip nat outside"
    if not nat.rules:
        return f"no ip nat inside source command on {name} covers {packet.source}"
    reasons = []
    for rule in nat.rules:
        access_list = router.access_lists.get(rule.access_list)
        if access_list is None or not access_list.filters:
            reasons.append(f"access list {rule.access_list} on {name} does not exist or is empty")
        elif not _permits(router, rule, packet):
            reasons.append(f"access list {rule.access_list} on {name} does not permit "
                           f"{packet.source}")
        elif rule.pool is not None and nat.pool(rule.pool) is None:
            return f"pool {rule.pool} does not exist on {name}"
        else:
            return f"{name} {rule.interface} has no address to translate to"
    return reasons[0]


# --- Translations that have been used ---------------------------------------------


def remember(
    router: Router, protocol: str, local: IPv4Address, remote: IPv4Address, port: int | None
) -> None:
    """Note translated traffic once; the oldest entry goes when there are too many."""
    for flow in router.nat_flows:
        if (flow.protocol, flow.local, flow.remote, flow.remote_port) == (
            protocol, local, remote, port,
        ):
            return
    used = [
        f.local_port for f in router.nat_flows if (f.protocol, f.local) == (protocol, local)
    ]
    own_port = max(used, default=_FIRST_PORT.get(protocol, _CLIENT_PORT) - 1) + 1
    flow = NatFlow(
        protocol=protocol, local=local, local_port=own_port, remote=remote, remote_port=port
    )
    router.nat_flows = [*router.nat_flows, flow][-MAX_FLOWS:]


def translations(
    state: NetworkState, router: Router
) -> list[tuple[NatFlow, IPv4Address, int]]:
    """Remembered traffic with the outside address and port it has now.

    Hosts that share an address keep their port if it is free, and get the
    next one if not. Traffic that is no longer translated is left out.
    """
    found: list[tuple[NatFlow, IPv4Address, int]] = []
    taken: set[tuple[str, IPv4Address, int]] = set()
    for flow in router.nat_flows:
        packet = Packet(
            flow.local, flow.remote, flow.protocol,
            None if flow.remote_port is None else flow.local_port, flow.remote_port,
        )
        try:
            outside = translate_source(state, router, packet)
        except NoAddressLeft:
            continue
        if outside is None:
            continue
        port = flow.local_port
        while (flow.protocol, outside, port) in taken:
            port += 1
        taken.add((flow.protocol, outside, port))
        found.append((flow, outside, port))
    return found


# --- Details ----------------------------------------------------------------------


def _permits(router: Router, rule: NatRule, packet: Packet) -> bool:
    """A list that does not exist or is empty selects nothing here."""
    access_list = router.access_lists.get(rule.access_list)
    entry = None if access_list is None else access_list.deciding_entry(packet)
    return entry is not None and entry.action == "permit"


def _rule_for(router: Router, packet: Packet) -> NatRule | None:
    return next((rule for rule in router.nat.rules if _permits(router, rule, packet)), None)


def _uses(router: Router, rule: NatRule, packet: Packet, address: IPv4Address) -> bool:
    """Whether the host with ``address`` would be translated by ``rule`` too."""
    if any(static.local == address for static in router.nat.static):
        return False
    return _rule_for(router, replace(packet, source=address)) == rule


def _inside_hosts(state: NetworkState, router: Router) -> list[IPv4Address]:
    """Addresses of the PCs and servers behind the inside interfaces, in order."""
    return sorted(
        interface.ip_address
        for device in state.topology.devices.values()
        if isinstance(device, Host)
        for interface in device.interfaces.values()
        if interface.ip_address is not None
        and any(
            hop.nat == "inside" for hop, _next in route_hops(state, router, interface.ip_address)
        )
    )


__all__ = [
    "NoAddressLeft",
    "answers_for",
    "is_translated_address",
    "remember",
    "static_local",
    "translate_source",
    "translations",
    "why_untranslated",
]
