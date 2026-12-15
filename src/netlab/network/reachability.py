"""Whether one device can reach another, worked out from configuration.

There is no packet simulation: a ping succeeds when a path exists there *and*
back. Each leg repeats two steps until it arrives:

1. **Routing** — the sending device picks an interface on a connected network.
   Otherwise a host uses its default gateway and a router its static routes.
2. **Switching** — the frame is flooded through the VLAN from that interface to
   find who owns the next address.

A router checks access lists on the way: ``in`` when a packet arrives on the
interface and ``out`` when it is passed on, but not ``out`` on what the router
sends itself. Nothing remembers connections, so replies are checked as well.

Not modelled: dynamic routes, spanning tree (a loop is simply walked
once), DTP (a port with no mode set is an access port, decision B8) and proxy
ARP.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from ipaddress import IPv4Address, IPv4Network

from netlab.core.enums import DeviceType, SwitchportMode, VlanStatus
from netlab.devices.acl import Packet
from netlab.devices.base import Device
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.network.routing import connected_interface, connected_networks, route_hops
from netlab.network.state import NetworkState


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


def connect_to_port(
    state: NetworkState, source: str, address: str | IPv4Address, port: int
) -> bool | None:
    """Open a TCP connection: ``True`` if accepted, ``False`` if refused.

    ``None`` means no answer at all. Services are not modelled: a server
    accepts every port and any other device refuses.
    """
    target = IPv4Address(address)
    if _blocker(state, state.device(source), target, traffic=Traffic("tcp", port)):
        return None
    return any(
        device.device_type is DeviceType.SERVER and _owns(state, device, target)
        for device in state.topology.devices.values()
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


def _blocker(
    state: NetworkState,
    device: Device,
    target: IPv4Address,
    goal: Device | None = None,
    traffic: Traffic = PING,
) -> _Blocked | None:
    """Why ``target`` gives no answer; with ``goal``, that device must answer."""
    try:
        if _owns(state, device, target):
            answering = device
        else:
            # The echo carries the address of the interface it left from.
            senders = {hop[0].ip_address for hop in _next_hops(state, device, target)}
            client_port = None if traffic.port is None else _CLIENT_PORT
            request = Packet(_UNKNOWN, target, traffic.protocol, client_port, traffic.port)
            answering = _deliver(state, device, request)
    except _Blocked as blocked:
        return blocked
    if goal is not None and answering is not goal:
        return _Blocked(
            f"{answering.node_id} and {goal.node_id} both have the address {target}"
        )
    if answering is device:
        return None
    for sender in sorted(address for address in senders if address is not None):
        reply = Packet(
            target, sender, traffic.protocol, traffic.port, client_port, is_reply=True
        )
        try:
            receiver = _deliver(state, answering, reply)
        except _Blocked as blocked:
            return type(blocked)(f"{answering.node_id} cannot reply: {blocked}")
        if receiver is not device:
            return _Blocked(
                f"{device.node_id} and {receiver.node_id} both have the address {sender}"
            )
    return None


def _deliver(
    state: NetworkState, device: Device, packet: Packet, visited: tuple[str, ...] = ()
) -> Device:
    """Follow a packet from ``device``; returns the device that receives it.

    Equally good routes share the traffic, so every one of them has to work.
    """
    target = packet.destination
    if _owns(state, device, target):
        return device
    if device.node_id in visited:
        raise _Blocked(f"packets for {target} go round in a loop")
    # Only routers pass on packets that are not their own.
    if visited and not isinstance(device, Router):
        raise _Blocked(f"{device.node_id} is not a router, so it cannot pass packets on")
    receivers: dict[str, Device] = {}
    for interface, next_address in _next_hops(state, device, target):
        if packet.source == _UNKNOWN:
            assert interface.ip_address is not None
            sent = replace(packet, source=interface.ip_address)
        else:
            sent = packet
        if visited:
            _filter(device, interface, "out", sent)
        owners = [
            (node_id, name)
            for node_id, name in _segment(state, device, interface)
            if state.get_interface(node_id, name).ip_address == next_address
        ]
        if len(owners) > 1:
            raise _Blocked(f"more than one device has the address {next_address}")
        if not owners:
            kind = "next hop" if isinstance(device, Router) else "default gateway"
            role = "" if next_address == target else f", the {kind} of {device.node_id}"
            raise _Blocked(_why_no_owner(state, device, interface, next_address, role))
        neighbour = state.device(owners[0][0])
        _filter(neighbour, neighbour.get_interface(owners[0][1]), "in", sent)
        receiver = _deliver(state, neighbour, sent, (*visited, device.node_id))
        receivers[receiver.node_id] = receiver
    if len(receivers) > 1:
        raise _Blocked(f"more than one device has the address {target}")
    return next(iter(receivers.values()))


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
    return any(
        interface.ip_address == address for interface, _network in connected_networks(state, device)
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
    if isinstance(device, Host) and device.default_gateway is not None:
        interface = connected_interface(state, device, device.default_gateway)
        if interface is not None:
            return [(interface, device.default_gateway)]
    raise _Blocked(_why_no_route(state, device, target))


# --- Switching ------------------------------------------------------------------


def _segment(
    state: NetworkState, device: Device, interface: Interface
) -> set[tuple[str, str]]:
    """Every other interface a frame sent from ``interface`` arrives at."""
    found: set[tuple[str, str]] = set()
    flooded: set[tuple[str, int]] = set()
    # Frames on the wire: the (device, port) they leave from and their 802.1Q tag.
    wire: list[tuple[str, str, int | None]] = []

    def flood(switch: Switch, vlan: int, came_from: str | None) -> None:
        if (switch.node_id, vlan) in flooded or not _knows(switch, vlan):
            return
        flooded.add((switch.node_id, vlan))
        svi = f"Vlan{vlan}"
        if svi in switch.interfaces and state.interface_is_up(switch.node_id, svi):
            found.add((switch.node_id, svi))
        for name in switch.interface_names:
            port = switch.get_interface(name)
            if name != came_from and not port.is_virtual and port.carries_vlan(vlan):
                wire.append((switch.node_id, name, _tag(port, vlan)))

    if isinstance(device, Switch):
        if interface.name.startswith("Vlan"):
            flood(device, int(interface.name.removeprefix("Vlan")), None)
    elif interface.is_subinterface:
        if interface.encapsulation_vlan is not None:
            assert interface.parent is not None
            wire.append((device.node_id, interface.parent, interface.encapsulation_vlan))
    else:
        wire.append((device.node_id, interface.name, None))

    while wire:
        node_id, name, tag = wire.pop()
        far_end = state.connected_endpoint(node_id, name)
        if far_end is None or not state.interface_is_up(node_id, name):
            continue
        receiver = state.device(far_end.device)
        port = receiver.get_interface(far_end.interface)
        if isinstance(receiver, Switch):
            vlan = _incoming_vlan(port, tag)
            if vlan is not None:
                flood(receiver, vlan, port.name)
        elif tag is None:
            found.add((receiver.node_id, port.name))
        else:
            found.update(
                (receiver.node_id, sub.name)
                for sub in receiver.interfaces.values()
                if sub.parent == port.name
                and sub.encapsulation_vlan == tag
                and state.interface_is_up(receiver.node_id, sub.name)
            )
    found.discard((device.node_id, interface.name))
    return found


def _knows(switch: Switch, vlan: int) -> bool:
    entry = switch.vlans.get(vlan)
    return entry is not None and entry.status is VlanStatus.ACTIVE


def _tag(port: Interface, vlan: int) -> int | None:
    """The tag a frame in ``vlan`` leaves ``port`` with; the native VLAN has none."""
    if port.switchport_mode is SwitchportMode.TRUNK and vlan != port.native_vlan:
        return vlan
    return None


def _incoming_vlan(port: Interface, tag: int | None) -> int | None:
    """The VLAN a switch puts an arriving frame in, or ``None`` if it is dropped."""
    if port.switchport_mode is not SwitchportMode.TRUNK:
        return port.access_vlan if tag is None else None
    vlan = port.native_vlan if tag is None else tag
    return vlan if port.carries_vlan(vlan) else None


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
    return f"the link between {_label(device, port)} and {_label(other, other_port)} is down"


def _why_no_route(state: NetworkState, device: Device, target: IPv4Address) -> str:
    name = device.node_id
    gateway = device.default_gateway if isinstance(device, Host) else None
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
        return f"{name} has no interface on the network of {target}, and no route to it"
    if not isinstance(device, Host):
        return f"{name} has no interface on the network of {target}"
    if gateway is None:
        return f"{name} has no default gateway"
    return f"the default gateway of {name}, {gateway}, is not on its own network"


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
        return f"no device has the address {address}{role}"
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

    Returned as the (device, port) each hop leaves from.
    """

    def exits(switch: Switch) -> list[str]:
        return [n for n in switch.interface_names if not switch.get_interface(n).is_virtual]

    first = exits(device) if isinstance(device, Switch) else [interface.parent or interface.name]
    paths = [[(device.node_id, name)] for name in first]
    seen = {device.node_id}
    for path in paths:  # grows while it is walked: breadth first
        far_end = state.connected_endpoint(*path[-1])
        if far_end is None:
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
    "Traffic",
    "can_ping",
    "connect_to_port",
    "stopped_by_access_list",
    "why_unreachable",
]
