"""Whether one device can reach another, worked out from configuration.

There is no packet simulation: a ping succeeds when a path exists there *and*
back. Each leg repeats two steps until it arrives:

1. **Routing** — the sending device picks an interface on a connected network.
   Otherwise a host uses its default gateway and a router its routing table.
2. **Switching** — the frame is flooded through the VLAN from that interface to
   find who owns the next address.

A router checks access lists on the way: ``in`` when a packet arrives on the
interface and ``out`` when it is passed on, but not ``out`` on what the router
sends itself. Nothing remembers connections, so replies are checked as well.

A router with ``ip nat`` changes addresses between its inside and outside. On
the way in that happens after the access list and before routing; on the way out
after routing and before the access list.

Frames are flooded over ports that spanning tree blocks as well. That arrives at
the same devices, because the tree joins every switch.

Not modelled: DTP (a port with no
mode set is an access port, decision B8) and proxy ARP.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from ipaddress import IPv4Address, IPv4Network

from netlab.core.enums import DeviceType, LinkStatus, SwitchportMode
from netlab.devices.acl import Packet
from netlab.devices.base import Device
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.management import Protocol
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.network import arp_inspection
from netlab.network.hsrp import answers_virtual
from netlab.network.nat import (
    NoAddressLeft,
    answers_for,
    is_translated_address,
    remember,
    static_local,
    translate_source,
    why_untranslated,
)
from netlab.network.ospf import why_no_ospf_route
from netlab.network.routing import connected_interface, connected_networks, route_hops
from netlab.network.state import NetworkState
from netlab.network.switching import _incoming_vlan, _knows, _segment, _tag


class _Blocked(Exception):
    """Traffic cannot get through; the message says what is in the way."""

    by_access_list = False


class _Filtered(_Blocked):
    by_access_list = True


@dataclass(frozen=True)
class Traffic:
    """What is sent: a ping, or a connection to a TCP or UDP port."""

    protocol: str = "icmp"
    port: int | None = None

    def __str__(self) -> str:
        return "ping" if self.port is None else f"{self.protocol.upper()} port {self.port}"


PING = Traffic()
_CLIENT_PORT = 49152
_UNKNOWN = IPv4Address(0)


def can_ping(state: NetworkState, source: str, address: str | IPv4Address) -> bool:
    """Whether ``source`` gets an answer from ``address``."""
    return _blocker(state, state.device(source), IPv4Address(address)) is None


def follow_ping(state: NetworkState, source: str, address: IPv4Address) -> FollowedPing:
    """The way a ping takes, as far as it gets."""
    trace = _Trace()
    blocked = _blocker(state, state.device(source), address, trace=trace)
    if blocked is not None and not trace.request_legs:  # never arrived
        return FollowedPing(tuple(trace.legs), (), False)
    return FollowedPing(tuple(trace.request_legs), tuple(trace.legs), blocked is None)


def connect_to_port(
    state: NetworkState, source: str, address: str | IPv4Address, port: int
) -> bool | None:
    """Open a TCP connection: ``True`` if accepted, ``False`` if refused.

    ``None`` means no answer at all. Services are not modelled: a server
    accepts every port, a router or switch only telnet and SSH as its vty
    lines allow, and any other device refuses.
    """
    if port in _LOGIN_PORTS.values():
        protocol = next(name for name, number in _LOGIN_PORTS.items() if number == port)
        return remote_login(state, source, address, protocol)[0]
    traffic = Traffic("tcp", port)
    device, target = state.device(source), IPv4Address(address)
    if _blocker(state, device, target, traffic=traffic):
        return None
    answering = _send(state, device, target, traffic, _Trace())[0].device
    return answering.device_type is DeviceType.SERVER


_LOGIN_PORTS: dict[Protocol, int] = {"telnet": 23, "ssh": 22}


def send_udp(
    state: NetworkState, source: str, address: str | IPv4Address, port: int
) -> tuple[Device, Packet] | str:
    """Who gets a UDP datagram from ``source``, and as what; or why it never arrives.

    The answer has to get back too, as it does for NTP and SNMP.
    """
    traffic = Traffic("udp", port)
    device, target = state.device(source), IPv4Address(address)
    blocked = _blocker(state, device, target, traffic=traffic)
    if blocked is not None:
        return str(blocked)
    arrival = _send(state, device, target, traffic, _Trace())[0]
    return arrival.device, arrival.packet


def remote_login(
    state: NetworkState,
    source: str,
    address: str | IPv4Address,
    protocol: Protocol,
    username: str | None = None,
) -> tuple[bool | None, str]:
    """Sign in by telnet or SSH: whether it works, and why not, or who answered.

    ``None`` means no answer at all, ``False`` a refusal by the device.
    """
    traffic = Traffic("tcp", _LOGIN_PORTS[protocol])
    device, target = state.device(source), IPv4Address(address)
    blocked = _blocker(state, device, target, traffic=traffic)
    if blocked is not None:
        return None, str(blocked)
    arrival = _send(state, device, target, traffic, _Trace())[0]
    answering = arrival.device
    if isinstance(answering, Router | Switch):
        refusal = access_class_refusal(answering, arrival.packet) or answering.management.refusal(
            protocol, username
        )
        if refusal is not None:
            return False, f"{answering.node_id}: {refusal}"
        return True, answering.node_id
    if answering.device_type is DeviceType.SERVER:
        return True, answering.node_id
    return False, f"{answering.node_id} is a {answering.device_type.value}: it takes no logins"


def access_class_refusal(device: Router | Switch, packet: Packet) -> str | None:
    """Why ``access-class`` on the vty lines refuses this connection, if it does.

    As on IOS, a list that does not exist, or has only remarks, lets everyone in.
    """
    name = device.management.vty.access_class
    access_list = device.access_lists.get(name or "")
    if access_list is None or not access_list.filters:
        return None
    entry = access_list.deciding_entry(packet)
    if entry is not None and entry.action == "permit":
        return None
    why = "no entry permits it" if entry is None else f"entry {entry.sequence} denies it"
    return f"access-class {name} on the vty lines refuses {packet.source}: {why}"


def refused_by_access_class(
    state: NetworkState, source: str, address: str | IPv4Address, protocol: Protocol
) -> bool:
    """Whether the device at ``address`` answers ``source`` but its access-class refuses it."""
    traffic = Traffic("tcp", _LOGIN_PORTS[protocol])
    device, target = state.device(source), IPv4Address(address)
    if _blocker(state, device, target, traffic=traffic) is not None:
        return False
    arrival = _send(state, device, target, traffic, _Trace())[0]
    answering = arrival.device
    return isinstance(answering, Router | Switch) and (
        access_class_refusal(answering, arrival.packet) is not None
    )


def why_unreachable(
    state: NetworkState, source: str, destination: str, traffic: Traffic = PING
) -> str | None:
    """What stops ``source`` reaching ``destination``, or ``None`` if it can.

    Names the first obstacle on the way there, or else on the way back.
    """
    obstacle = _obstacle(state, source, destination, traffic)
    return None if obstacle is None else str(obstacle)


def stopped_by_access_list(
    state: NetworkState, source: str, destination: str, traffic: Traffic = PING
) -> bool:
    """Whether an access list, rather than a fault, keeps the traffic out."""
    obstacle = _obstacle(state, source, destination, traffic)
    return obstacle is not None and obstacle.by_access_list


def _obstacle(
    state: NetworkState, source: str, destination: str, traffic: Traffic
) -> _Blocked | None:
    device, goal = state.device(source), state.device(destination)
    reasons: list[_Blocked] = []
    for interface in goal.interfaces.values():
        if interface.ip_address is not None:
            reason = _blocker(state, device, interface.ip_address, goal, traffic)
            if reason is None:
                return None
            reasons.append(reason)
    return reasons[0] if reasons else _Blocked(f"{goal.node_id} has no IP address")


@dataclass(frozen=True)
class _Arrival:
    """A device that receives a packet, and the packet as it looks by then."""

    device: Device
    packet: Packet


@dataclass(frozen=True)
class Leg:
    """One step of a packet, from a host or router to the next, past any switches."""

    sender: str
    interface: str
    receiver: str


@dataclass(frozen=True)
class FollowedPing:
    request: tuple[Leg, ...]
    reply: tuple[Leg, ...]
    answered: bool


@dataclass
class _Trace:
    """What the routers on the way did to a packet, and the way it took."""

    # (router, protocol, outside address) -> inside address, for the replies
    inside: dict[tuple[str, str, IPv4Address], IPv4Address] = field(default_factory=dict)
    translated: list[tuple[Router, Packet]] = field(default_factory=list)
    untranslated: list[str] = field(default_factory=list)
    # The path taken last: with several, that is the one that fails, if any does.
    legs: list[Leg] = field(default_factory=list)
    request_legs: list[Leg] = field(default_factory=list)


def _blocker(
    state: NetworkState,
    device: Device,
    target: IPv4Address,
    goal: Device | None = None,
    traffic: Traffic = PING,
    trace: _Trace | None = None,
) -> _Blocked | None:
    """Why ``target`` gives no answer; with ``goal``, that device must answer."""
    trace = _Trace() if trace is None else trace
    try:
        arrivals = _send(state, device, target, traffic, trace)
    except _Blocked as blocked:
        return blocked
    trace.request_legs, trace.legs = trace.legs, []
    answering = arrivals[0].device
    if goal is not None and answering is not goal:
        return _Blocked(
            f"{answering.node_id} and {goal.node_id} both have the address {target}"
        )
    if answering is device:
        return None
    requests = {(a.packet.source, a.packet.destination): a.packet for a in arrivals}
    for (sender, asked), request in sorted(requests.items(), key=lambda item: item[0]):
        reply = Packet(
            asked, sender, traffic.protocol, traffic.port, request.source_port, is_reply=True
        )
        try:
            answers = _walk(state, answering, reply, trace)
        except _Blocked as blocked:
            why = "".join(f" ({reason})" for reason in trace.untranslated[:1])
            return type(blocked)(f"{answering.node_id} cannot reply: {blocked}{why}")
        for answer in answers:
            if answer.device is not device:
                return _Blocked(
                    f"{device.node_id} and {answer.device.node_id} both have the address {sender}"
                )
            if answer.packet.source != target:
                return _Blocked(
                    f"the answer comes from {answer.packet.source} instead of {target}, "
                    f"so {device.node_id} ignores it"
                )
    return None


def _send(
    state: NetworkState, device: Device, target: IPv4Address, traffic: Traffic, trace: _Trace
) -> list[_Arrival]:
    """Send a request; it carries the address of the interface it leaves from."""
    client_port = None if traffic.port is None else _CLIENT_PORT
    request = Packet(_UNKNOWN, target, traffic.protocol, client_port, traffic.port)
    return _walk(state, device, request, trace)


def _deliver(state: NetworkState, device: Device, packet: Packet) -> Device:
    """Follow a packet from ``device``; returns the device that receives it."""
    return _walk(state, device, packet, _Trace())[0].device


def _walk(
    state: NetworkState,
    device: Device,
    packet: Packet,
    trace: _Trace,
    arrived: Interface | None = None,
    visited: tuple[str, ...] = (),
) -> list[_Arrival]:
    """Follow a packet from ``device`` by every way it can take.

    Equally good routes share the traffic, so every one of them has to work.
    """
    if isinstance(device, Router) and arrived is not None and arrived.nat == "outside":
        packet = _to_inside(device, packet, trace)
    target = packet.destination
    del trace.legs[len(visited):]  # a path tried before this one
    if _owns(state, device, target):
        return [_Arrival(device, packet)]
    if device.node_id in visited:
        raise _Blocked(f"packets for {target} go round in a loop")
    # Only routers pass on packets that are not their own.
    if visited and not isinstance(device, Router):
        raise _Blocked(f"{device.node_id} is not a router, so it cannot pass packets on")
    arrivals: list[_Arrival] = []
    for interface, next_address in _next_hops(state, device, target):
        del trace.legs[len(visited):]
        if packet.source == _UNKNOWN:
            assert interface.ip_address is not None
            sent = replace(packet, source=interface.ip_address)
        else:
            sent = packet
        if arrived is not None:
            assert isinstance(device, Router)
            sent = _to_outside(state, device, arrived, interface, sent, trace)
            _filter(device, interface, "out", sent)
        owners = [
            (node_id, name)
            for node_id, name in _segment(state, device, interface)
            if _answers(
                state, state.device(node_id), state.get_interface(node_id, name), next_address
            )
        ]
        if owners and arp_inspection.anywhere(state):
            owners = _arp_checked(state, device, interface, owners)
        if len(owners) > 1:
            raise _Blocked(f"more than one device has the address {next_address}")
        if not owners:
            kind = "next hop" if isinstance(device, Router) else "default gateway"
            role = "" if next_address == target else f", the {kind} of {device.node_id}"
            raise _Blocked(_why_no_owner(state, device, interface, next_address, role))
        neighbour = state.device(owners[0][0])
        port = neighbour.get_interface(owners[0][1])
        trace.legs.append(Leg(device.node_id, interface.name, neighbour.node_id))
        _filter(neighbour, port, "in", sent)
        arrivals += _walk(state, neighbour, sent, trace, port, (*visited, device.node_id))
    if len({arrival.device.node_id for arrival in arrivals}) > 1:
        raise _Blocked(f"more than one device has the address {target}")
    return arrivals


def _arp_checked(
    state: NetworkState, device: Device, interface: Interface, owners: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """The owners whose ARP reply gets through, if ``device``'s own request does.

    Dynamic ARP inspection drops an answer that the snooping table does not
    back, such as one from a host that claims the gateway's address.
    """
    kept, reasons = [], []
    for node_id, name in owners:
        owner = state.device(node_id)
        why = arp_inspection.arp_dropped(
            state, owner, owner.get_interface(name), (device.node_id, interface.name)
        )
        if why is None:
            kept.append((node_id, name))
        else:
            reasons.append(why)
    if not kept:
        raise _Blocked("; ".join(reasons))  # every reply dropped: the real one's too
    if len(kept) == 1:
        why = arp_inspection.arp_dropped(state, device, interface, kept[0])
        if why is not None:
            raise _Blocked(why)
    return kept


# --- Address translation ----------------------------------------------------------


def seen_as(
    state: NetworkState, source: str, destination: str
) -> tuple[list[IPv4Address], str | None]:
    """The addresses ``destination`` sees a ping from ``source`` come from.

    With it comes the reason there are none, or the reason they were not
    translated.
    """
    device, goal = state.device(source), state.device(destination)
    reason: str | None = f"{goal.node_id} has no IP address"
    for interface in goal.interfaces.values():
        if interface.ip_address is None:
            continue
        trace = _Trace()
        try:
            arrivals = _send(state, device, interface.ip_address, PING, trace)
        except _Blocked as blocked:
            reason = str(blocked)
            continue
        return (
            sorted({arrival.packet.source for arrival in arrivals}),
            next(iter(trace.untranslated), None),
        )
    return [], reason


def why_not_at(
    state: NetworkState, source: str, address: IPv4Address, destination: str
) -> str | None:
    """What stops ``source`` reaching ``destination`` at a translated ``address``."""
    obstacle = _blocker(state, state.device(source), address, state.device(destination))
    return None if obstacle is None else str(obstacle)


def remember_translations(
    state: NetworkState, source: str, address: str | IPv4Address, traffic: Traffic = PING
) -> None:
    """Enter traffic that was really sent in the translation tables on its way."""
    trace = _Trace()
    _blocker(state, state.device(source), IPv4Address(address), traffic=traffic, trace=trace)
    for router, packet in trace.translated:
        remember(
            router, packet.protocol, packet.source, packet.destination, packet.destination_port
        )


def _answers(
    state: NetworkState, device: Device, interface: Interface, address: IPv4Address
) -> bool:
    return interface.ip_address == address or (
        isinstance(device, Router)
        and (
            answers_for(device, interface, address)
            or answers_virtual(state, device, interface, address)
        )
    )


def _to_inside(router: Router, packet: Packet, trace: _Trace) -> Packet:
    """Put the inside address back on a packet that comes in from outside."""
    outside = packet.destination
    local = trace.inside.get((router.node_id, packet.protocol, outside))
    if local is None or not packet.is_reply:
        local = static_local(router, outside)
    if local is not None:
        return replace(packet, destination=local)
    if is_translated_address(router, outside):
        raise _Blocked(
            f"{router.node_id} only uses {outside} for traffic that starts inside; "
            "a static translation works in both directions"
        )
    return packet


def _to_outside(
    state: NetworkState,
    router: Router,
    arrived: Interface,
    leaving: Interface,
    packet: Packet,
    trace: _Trace,
) -> Packet:
    """Translate the source of a packet that goes from inside to outside."""
    outside = None
    if (arrived.nat, leaving.nat) == ("inside", "outside"):
        try:
            outside = translate_source(state, router, packet)
        except NoAddressLeft as error:
            raise _Blocked(str(error)) from error
    if outside is None:
        reason = why_untranslated(router, arrived, leaving, packet)
        if reason is not None and not packet.is_reply:
            trace.untranslated.append(reason)
        return packet
    if not packet.is_reply:
        trace.inside[router.node_id, packet.protocol, outside] = packet.source
        trace.translated.append((router, packet))
    return replace(packet, source=outside)


# --- Access lists ---------------------------------------------------------------


def _filter(device: Device, interface: Interface, direction: str, packet: Packet) -> None:
    """Raise if the access list applied to ``interface`` stops ``packet``."""
    if not isinstance(device, Router):
        return
    name = interface.access_group_in if direction == "in" else interface.access_group_out
    access_list = device.access_lists.get(name or "")
    if access_list is None or not access_list.filters:
        return
    entry = access_list.deciding_entry(packet)
    if entry is None or entry.action == "deny":
        why = "no entry permits it" if entry is None else f"entry {entry.sequence} denies it"
        raise _Filtered(
            f"access list {name} ({direction} on {_label(device, interface)}) stops traffic "
            f"from {packet.source} to {packet.destination}: {why}"
        )


# --- Routing --------------------------------------------------------------------


def _owns(state: NetworkState, device: Device, address: IPv4Address) -> bool:
    """Its own address, or an HSRP virtual one while it is the active router."""
    return any(
        interface.ip_address == address or answers_virtual(state, device, interface, address)
        for interface, _network in connected_networks(state, device)
    )


def _next_hops(
    state: NetworkState, device: Device, target: IPv4Address
) -> list[tuple[Interface, IPv4Address]]:
    """``(outgoing interface, address to hand the packet to)`` for each way there."""
    if isinstance(device, Router):
        hops = route_hops(state, device, target)
        if hops:
            return [(interface, address or target) for interface, address in hops]
        raise _Blocked(_why_no_route(state, device, target))
    interface = connected_interface(state, device, target)
    if interface is not None:
        return [(interface, target)]
    if isinstance(device, Host | Switch) and device.default_gateway is not None:
        interface = connected_interface(state, device, device.default_gateway)
        if interface is not None:
            return [(interface, device.default_gateway)]
    raise _Blocked(_why_no_route(state, device, target))


# --- Explaining a failure --------------------------------------------------------
# Only reached once traffic is known to be blocked; nothing here decides whether
# it gets through.


def _label(device: Device, interface: Interface) -> str:
    return f"{device.node_id} {interface.short_name}"


def _why_down(state: NetworkState, device: Device, interface: Interface) -> str:
    port = interface
    if interface.admin_enabled and interface.parent is not None:
        port = device.get_interface(interface.parent)
    if not port.admin_enabled:
        return f"{_label(device, port)} is shut down"
    if port.is_virtual:
        return f"{_label(device, port)} is down because its VLAN has no working port"
    far_end = state.connected_endpoint(device.node_id, port.name)
    if far_end is None:
        return f"{_label(device, port)} is not connected to anything"
    other = state.device(far_end.device)
    other_port = other.get_interface(far_end.interface)
    if not other_port.admin_enabled:
        return f"{_label(other, other_port)} is shut down"
    for guarded, at in ((device, port), (other, other_port)):
        if state.topology.err_disabled(guarded.node_id, at.name):
            return f"BPDU guard took {_label(guarded, at)} down: there is a switch behind it"
        if state.topology.suspended(guarded.node_id, at.name):
            return (
                f"{_label(guarded, at)} is suspended: its settings differ from "
                f"Po{at.channel_group}"
            )
        if state.topology.security_shutdown(guarded.node_id, at.name):
            refused = state.topology.port_security(guarded.node_id, at.name).refused
            return (
                f"port security took {_label(guarded, at)} down: it does not allow "
                f"the address {refused[0]}"
            )
    return f"the link between {_label(device, port)} and {_label(other, other_port)} is down"


def _why_no_route(state: NetworkState, device: Device, target: IPv4Address) -> str:
    name = device.node_id
    gateway = device.default_gateway if isinstance(device, Host | Switch) else None
    wanted = [target] if gateway is None else [target, gateway]
    routes = (
        [route for route in device.static_routes if target in route.network]
        if isinstance(device, Router)
        else []
    )
    wanted += [route.next_hop for route in routes]
    addressed = [i for i in device.interfaces.values() if i.cidr is not None]
    if not addressed:
        return f"{name} has no IP address"
    for interface in addressed:
        network = IPv4Network(str(interface.cidr), strict=False)
        if any(address in network for address in wanted) and not state.interface_is_up(
            name, interface.name
        ):
            return _why_down(state, device, interface)
    if routes:
        return (
            f"the route on {name} to {routes[0].network} is not used: {name} cannot "
            f"reach its next hop, {routes[0].next_hop}"
        )
    if isinstance(device, Router):
        missing = why_no_ospf_route(state, device, target) or _ospf_interface_down(state)
        if missing is not None:
            return f"{name} has no route to {target}: {missing}"
        return f"{name} has no interface on the network of {target}, and no route to it"
    if not isinstance(device, Host | Switch):
        return f"{name} has no interface on the network of {target}"
    if gateway is None:
        return f"{name} has no default gateway"
    return f"the default gateway of {name}, {gateway}, is not on its own network"


def _ospf_interface_down(state: NetworkState) -> str | None:
    """The first interface that would take part in OSPF if it were up."""
    for device in state.topology.devices.values():
        if not isinstance(device, Router) or device.ospf is None:
            continue
        for interface in device.interfaces.values():
            address = interface.ip_address
            if address is None or device.ospf.area_of(address) is None:
                continue
            if not state.interface_is_up(device.node_id, interface.name):
                return _why_down(state, device, interface)
    return None


def _why_no_owner(
    state: NetworkState,
    device: Device,
    interface: Interface,
    address: IPv4Address,
    role: str,
) -> str:
    """Why nobody on the segment of ``interface`` answers for ``address``."""
    holders = [
        (other, candidate)
        for other in state.topology.devices.values()
        if other is not device
        for candidate in other.interfaces.values()
        if candidate.ip_address == address
    ]
    if not holders:
        return _why_no_virtual(state, address, role) or f"no device has the address {address}{role}"
    owner, held_by = holders[0]
    if not state.interface_is_up(owner.node_id, held_by.name):
        return _why_down(state, owner, held_by)
    if IPv4Network(str(interface.cidr), strict=False) != IPv4Network(
        str(held_by.cidr), strict=False
    ):
        # Blaming a VLAN here would send the student to a switch that is fine.
        return (
            f"{device.node_id} ({interface.cidr}) and {owner.node_id} ({held_by.cidr}) "
            "do not share a network; check their addresses and masks"
        )
    return _why_dropped(state, device, interface, owner, held_by)


def _why_no_virtual(state: NetworkState, address: IPv4Address, role: str) -> str | None:
    """When ``address`` is an HSRP virtual address that no active router answers for."""
    for device in state.topology.devices.values():
        for interface in device.interfaces.values():
            for group, settings in interface.standby.items():
                if settings.ip != address:
                    continue
                if not state.interface_is_up(device.node_id, interface.name):
                    return _why_down(state, device, interface)
                if interface.ip_address is None:
                    return (
                        f"{device.node_id} {interface.short_name} has standby {group} "
                        f"ip {address}{role}, but no address of its own: HSRP needs one"
                    )
    return None


def _why_dropped(
    state: NetworkState, device: Device, interface: Interface, owner: Device, held_by: Interface
) -> str:
    """Walk the cables towards ``owner`` and name the first port that refuses."""
    for sub, node in ((interface, device), (held_by, owner)):
        if sub.is_subinterface and sub.encapsulation_vlan is None:
            return f"{_label(node, sub)} has no encapsulation configured"
        if isinstance(node, Switch) and not sub.name.startswith("Vlan"):
            return (
                f"the address on {_label(node, sub)} is not in any VLAN; "
                "a switch needs it on a VLAN interface"
            )
    path = _cables(state, device, interface, owner, held_by)
    if path is None:
        return f"{device.node_id} and {owner.node_id} are not joined by switches"
    vlan: int | None = None
    tag = interface.encapsulation_vlan
    if isinstance(device, Switch):
        vlan = int(interface.name.removeprefix("Vlan"))
    for node_id, name in path:
        here = state.device(node_id)
        port = here.get_interface(name)
        if isinstance(here, Switch):
            assert vlan is not None
            if not _knows(here, vlan):
                return _unknown_vlan(here, vlan)
            if not port.carries_vlan(vlan):
                return _refusal(here, port, vlan)
            tag = _tag(port, vlan)
        if not state.interface_is_up(node_id, name):
            return _why_down(state, here, port)
        far_end = state.connected_endpoint(node_id, name)
        assert far_end is not None
        receiver = state.device(far_end.device)
        if isinstance(receiver, Switch):
            entry = receiver.get_interface(far_end.interface)
            vlan = _incoming_vlan(entry, tag)
            if vlan is None:
                return _refusal(receiver, entry, entry.native_vlan if tag is None else tag)
            sender = device.mac_address(interface.name)
            if state.topology.refuses(receiver.node_id, entry.name, sender):
                return (
                    f"port security on {_label(receiver, entry)} does not allow "
                    f"{sender}, the address of {device.node_id}"
                )
    if isinstance(owner, Switch):
        assert vlan is not None
        if not _knows(owner, vlan):
            return _unknown_vlan(owner, vlan)
        return f"{_label(owner, held_by)} has the address, but the traffic is in VLAN {vlan}"
    arrives = "untagged" if tag is None else f"tagged with VLAN {tag}"
    expects = (
        f"traffic tagged with VLAN {held_by.encapsulation_vlan}"
        if held_by.is_subinterface
        else "untagged traffic"
    )
    return f"{_label(owner, held_by)} expects {expects}, but it arrives {arrives}"


def _unknown_vlan(switch: Switch, vlan: int) -> str:
    problem = "is not active" if vlan in switch.vlans else "does not exist"
    return f"VLAN {vlan} {problem} on {switch.node_id}"


def _refusal(switch: Switch, port: Interface, vlan: int) -> str:
    if port.switchport_mode is SwitchportMode.TRUNK:
        return f"VLAN {vlan} is not allowed on {_label(switch, port)}"
    return (
        f"{_label(switch, port)} is an access port in VLAN {port.access_vlan}, "
        f"but the traffic is in VLAN {vlan}"
    )


def _cables(
    state: NetworkState, device: Device, interface: Interface, owner: Device, held_by: Interface
) -> list[tuple[str, str]] | None:
    """The shortest way to ``owner`` through switches, ignoring configuration.

    Returned as the (device, port) each hop leaves from. A cable that is pulled
    out is only on it when there is no other way.
    """
    return _shortest(state, device, interface, owner, held_by, pulled=False) or _shortest(
        state, device, interface, owner, held_by, pulled=True
    )


def _shortest(
    state: NetworkState, device: Device, interface: Interface, owner: Device, held_by: Interface,
    *, pulled: bool,
) -> list[tuple[str, str]] | None:
    """As :func:`_cables`; ``pulled`` also follows cables that are pulled out."""

    def exits(switch: Switch) -> list[str]:
        return [n for n in switch.interface_names if not switch.get_interface(n).is_virtual]

    first = exits(device) if isinstance(device, Switch) else [interface.parent or interface.name]
    paths = [[(device.node_id, name)] for name in first]
    seen = {device.node_id}
    for path in paths:  # grows while it is walked: breadth first
        link, far_end = state.link_for(*path[-1]), state.connected_endpoint(*path[-1])
        if link is None or far_end is None or not (pulled or link.status == LinkStatus.UP):
            continue
        receiver = state.device(far_end.device)
        if receiver is owner and (
            isinstance(owner, Switch) or far_end.interface == (held_by.parent or held_by.name)
        ):
            return path
        if isinstance(receiver, Switch) and receiver.node_id not in seen:
            seen.add(receiver.node_id)
            paths.extend([*path, (receiver.node_id, name)] for name in exits(receiver))
    return None


__all__ = [
    "PING",
    "FollowedPing",
    "Leg",
    "Traffic",
    "can_ping",
    "connect_to_port",
    "follow_ping",
    "remember_translations",
    "refused_by_access_class",
    "remote_login",
    "send_udp",
    "seen_as",
    "stopped_by_access_list",
    "why_not_at",
    "why_unreachable",
]
