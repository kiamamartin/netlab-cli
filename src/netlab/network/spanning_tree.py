"""Spanning tree: which switch is the root, and which ports stay blocked.

Worked out per VLAN from configuration every time, like the rest of the
network: there are no timers, so the tree has always converged.

Blocking only takes redundant links out. The tree still joins every switch, so
it does not change who can reach whom, and ``switching`` does not need it. BPDU
guard does take links down; see :meth:`Topology.err_disabled`.

Not modelled: port priorities, the states between blocking and forwarding,
root guard, loop guard, MST and turning spanning tree off.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from netlab.devices.interface import Interface
from netlab.devices.switch import Switch
from netlab.network.state import NetworkState
from netlab.network.switching import _incoming_vlan, _knows, _tag

DEFAULT_PRIORITY = 32768
Role = Literal["Root", "Desg", "Altn", "Back"]
BridgeId = tuple[int, str]  # priority including the VLAN, and address
_Node = tuple[str, int]  # a switch in one VLAN


@dataclass(frozen=True)
class TreePort:
    """One working port of a switch in the tree of a VLAN."""

    interface: Interface
    role: Role
    cost: int
    number: int
    edge: bool

    @property
    def forwards(self) -> bool:
        return self.role in ("Root", "Desg")


@dataclass(frozen=True)
class SpanningTree:
    """The tree of one VLAN as one switch sees it."""

    vlan: int
    root_switch: str
    root: BridgeId
    bridge: BridgeId
    cost: int
    ports: tuple[TreePort, ...]

    @property
    def is_root(self) -> bool:
        return self.root == self.bridge

    @property
    def root_port(self) -> TreePort | None:
        return next((port for port in self.ports if port.role == "Root"), None)


def bridge_address(state: NetworkState, switch: Switch) -> str:
    """Made up, as NetLab has no MAC addresses: the lab's first switch has the lowest."""
    switches = [d.node_id for d in state.topology.devices.values() if isinstance(d, Switch)]
    return f"0200.0000.{switches.index(switch.node_id) + 1:04x}"


def port_cost(interface: Interface, vlan: int) -> int:
    """Configured for the VLAN or the port, or else from the speed."""
    configured = interface.stp_vlan_costs.get(vlan, interface.stp_cost)
    if configured is not None:
        return configured
    speeds = {"TenGigabitEthernet": 2, "GigabitEthernet": 4, "FastEthernet": 19}
    return next((cost for kind, cost in speeds.items() if interface.name.startswith(kind)), 100)


def spanning_tree(state: NetworkState, switch: Switch, vlan: int) -> SpanningTree | None:
    """The tree of ``vlan`` as ``switch`` sees it; ``None`` without a working port in it."""
    members = _member_ports(state, switch, vlan)
    if not members:
        return None
    here = (switch.node_id, vlan)
    neighbours = _connected(state, here)
    ids = {node: _bridge_id(state, node) for node in neighbours}
    root = min(ids, key=lambda node: ids[node])
    distance = _distances(state, neighbours, root)

    def claim(node: _Node, port: Interface) -> tuple[int, BridgeId, int]:
        """What a switch announces on a port; the lowest one wins the link."""
        return distance[node], ids[node], _number(_switch(state, node), port)

    peers = {port.name: (far, far_port) for port, far, far_port in neighbours[here]}
    root_port = min(
        peers,
        key=lambda name: (
            distance[peers[name][0]] + port_cost(switch.get_interface(name), vlan),
            claim(*peers[name])[1:],
            _number(switch, switch.get_interface(name)),
        ),
        default=None,
    )
    ports = []
    for port in members:
        role: Role = "Desg"
        if port.name in peers:
            far, far_port = peers[port.name]
            if here != root and port.name == root_port:
                role = "Root"
            elif claim(far, far_port) < claim(here, port):
                role = "Back" if far == here else "Altn"
        edge = switch.is_portfast(port) and port.name not in peers
        ports.append(TreePort(port, role, port_cost(port, vlan), _number(switch, port), edge))
    return SpanningTree(vlan, root[0], ids[root], ids[here], distance[here], tuple(ports))


def blocked_vlans(state: NetworkState, switch: Switch, interface: Interface) -> set[int]:
    """The VLANs whose traffic spanning tree keeps off a port."""
    far_end = state.connected_endpoint(switch.node_id, interface.name)
    if far_end is None or not isinstance(state.device(far_end.device), Switch):
        return set()
    found = set()
    for vlan in switch.vlans:
        tree = spanning_tree(state, switch, vlan) if interface.carries_vlan(vlan) else None
        for port in tree.ports if tree is not None else ():
            if port.interface.name == interface.name and not port.forwards:
                found.add(vlan)
    return found


def priority_to_win(state: NetworkState, switch: Switch, vlan: int) -> int | None:
    """The priority ``root primary`` sets, or ``None`` if none is low enough."""
    here = (switch.node_id, vlan)
    others = [
        _bridge_id(state, node) for node in _connected(state, here) if node[0] != switch.node_id
    ]
    usual = 24576
    if not others or (usual + vlan, bridge_address(state, switch)) < min(others):
        return usual
    needed = min(others)[0] // 4096 * 4096 - 4096
    return needed if needed > 0 else None  # IOS never picks 0 by itself


# --- Details ----------------------------------------------------------------------


def _switch(state: NetworkState, node: _Node) -> Switch:
    device = state.device(node[0])
    assert isinstance(device, Switch)
    return device


def _bridge_id(state: NetworkState, node: _Node) -> BridgeId:
    switch, vlan = _switch(state, node), node[1]
    priority = switch.stp_priorities.get(vlan, DEFAULT_PRIORITY)
    return priority + vlan, bridge_address(state, switch)


def _physical_ports(switch: Switch) -> list[Interface]:
    """In the order of their numbers, so that Gi0/2 comes before Gi0/10."""
    return sorted(
        (port for port in switch.interfaces.values() if not port.is_virtual),
        key=lambda port: (
            re.sub(r"\d.*", "", port.name),
            [int(number) for number in re.findall(r"\d+", port.name)],
        ),
    )


def _number(switch: Switch, port: Interface) -> int:
    return [other.name for other in _physical_ports(switch)].index(port.name) + 1


def _member_ports(state: NetworkState, switch: Switch, vlan: int) -> list[Interface]:
    if not _knows(switch, vlan):
        return []
    return [
        port
        for port in _physical_ports(switch)
        if port.carries_vlan(vlan) and state.interface_is_up(switch.node_id, port.name)
    ]


def _peers(state: NetworkState, node: _Node) -> Iterator[tuple[Interface, _Node, Interface]]:
    """Ports with a switch behind them that takes part: port, far switch, its port.

    Both ends must put each other's frames in the same pair of VLANs. Where
    the native VLANs differ, that may be VLAN 10 here and VLAN 20 there.
    """
    switch, vlan = _switch(state, node), node[1]
    for port in _member_ports(state, switch, vlan):
        far_end = state.connected_endpoint(switch.node_id, port.name)
        assert far_end is not None
        other = state.device(far_end.device)
        if not isinstance(other, Switch):
            continue
        far_port = other.get_interface(far_end.interface)
        far_vlan = _incoming_vlan(far_port, _tag(port, vlan))
        if far_vlan is None or not _knows(other, far_vlan):
            continue
        if _incoming_vlan(port, _tag(far_port, far_vlan)) == vlan:
            yield port, (other.node_id, far_vlan), far_port


_Neighbours = dict[_Node, list[tuple[Interface, _Node, Interface]]]


def _connected(state: NetworkState, start: _Node) -> _Neighbours:
    """Every switch that shares the tree with ``start``, and how they are joined."""
    found: _Neighbours = {}
    waiting = [start]
    while waiting:
        node = waiting.pop()
        if node not in found:
            found[node] = list(_peers(state, node))
            waiting.extend(far for _port, far, _far_port in found[node])
    return found


def _distances(state: NetworkState, neighbours: _Neighbours, root: _Node) -> dict[_Node, int]:
    """Cost to the root: each switch adds the cost of the port it receives on."""
    distance: dict[_Node, int] = {}
    queue = [(0, root)]
    while queue:
        cost, node = heapq.heappop(queue)
        if node in distance:
            continue
        distance[node] = cost
        for _port, far, far_port in neighbours[node]:
            heapq.heappush(queue, (cost + port_cost(far_port, far[1]), far))
    return distance


__all__ = [
    "DEFAULT_PRIORITY",
    "SpanningTree",
    "TreePort",
    "blocked_vlans",
    "bridge_address",
    "port_cost",
    "priority_to_win",
    "spanning_tree",
]
