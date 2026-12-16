"""The cables a ping crosses, there and back, for drawing it on the map.

``reachability`` decides where a packet goes from router to router. This module
fills in the switches in between, along the ports spanning tree leaves open.

A ping that fails ends at the last device that had the packet. Why is not said:
finding out is the exercise.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from ipaddress import IPv4Address

from netlab.devices.switch import Switch
from netlab.network.reachability import Leg, follow_ping
from netlab.network.spanning_tree import logical_port, spanning_tree
from netlab.network.state import NetworkState
from netlab.network.switching import _incoming_vlan, _knows, _tag


@dataclass(frozen=True)
class Crossing:
    """One cable, in the direction the packet takes."""

    device: str
    port: str  # short, as on the map
    far_device: str


@dataclass(frozen=True)
class PingPath:
    request: tuple[Crossing, ...]
    reply: tuple[Crossing, ...]
    answered: bool
    ends_at: str  # the device where the packet is last seen


def ping_path(state: NetworkState, source: str, address: str) -> PingPath:
    """Where a ping from ``source`` goes. Of equally good paths, one is shown."""
    followed = follow_ping(state, source, IPv4Address(address))
    request = tuple(c for leg in followed.request for c in _cables_of(state, leg))
    reply = tuple(c for leg in followed.reply for c in _cables_of(state, leg))
    ends_at = source
    for leg in (*followed.request, *followed.reply):
        ends_at = leg.receiver
    return PingPath(request, reply, followed.answered, ends_at)


_Place = tuple[str, str, int | None]  # device, port and tag of a frame being sent


def _cables_of(state: NetworkState, leg: Leg) -> list[Crossing]:
    """The way of one frame through the switches between two devices."""
    device, interface = state.device(leg.sender), state.get_interface(leg.sender, leg.interface)
    starts: list[_Place]
    if isinstance(device, Switch):
        vlan = int(interface.name.removeprefix("Vlan"))
        starts = list(_exits(state, device, vlan, None))
    else:
        starts = [(leg.sender, interface.parent or interface.name, interface.encapsulation_vlan)]
    paths: list[tuple[_Place, list[Crossing]]] = [(start, []) for start in starts]
    seen: set[tuple[str, int]] = set()
    for (node, port, tag), before in paths:  # grows while it is walked: breadth first
        far_end = state.connected_endpoint(node, port)
        if far_end is None or not state.interface_is_up(node, port):
            continue
        leaving = state.get_interface(node, port).short_name
        path = [*before, Crossing(node, leaving, far_end.device)]
        receiver = state.device(far_end.device)
        if not isinstance(receiver, Switch):
            if receiver.node_id == leg.receiver:
                return path
            continue
        entry = receiver.get_interface(far_end.interface)
        vlan_in = _incoming_vlan(entry, tag)
        if vlan_in is None or not _open(state, receiver, entry.name, vlan_in):
            continue
        if receiver.node_id == leg.receiver:
            return path
        if (receiver.node_id, vlan_in) not in seen:
            seen.add((receiver.node_id, vlan_in))
            paths.extend((e, path) for e in _exits(state, receiver, vlan_in, entry.name))
    return []


def _exits(
    state: NetworkState, switch: Switch, vlan: int, came_from: str | None
) -> Iterator[_Place]:
    if not _knows(switch, vlan):
        return
    for name in switch.interface_names:
        port = switch.get_interface(name)
        if name != came_from and not port.is_virtual and _open(state, switch, name, vlan):
            yield switch.node_id, name, _tag(port, vlan)


def _open(state: NetworkState, switch: Switch, name: str, vlan: int) -> bool:
    """Whether a port takes part in ``vlan`` and spanning tree does not block it."""
    tree = spanning_tree(state, switch, vlan)
    port = logical_port(state, switch, switch.get_interface(name)).name
    return tree is not None and any(p.interface.name == port and p.forwards for p in tree.ports)


__all__ = ["Crossing", "PingPath", "ping_path"]
