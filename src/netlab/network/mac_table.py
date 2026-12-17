"""What ``show mac address-table`` lists: who a switch can hear, and on which port.

Nothing is timed, so the table is the one a switch has once every device has
sent a frame: each address in reach of a VLAN, on the port that leads to it
through spanning tree. Addresses never age out. An address that port security
allows on a port is static there; one that it refuses is not in the table.
"""

from __future__ import annotations

from dataclasses import dataclass

from netlab.devices.switch import Switch
from netlab.network.ping_path import _exits, _open
from netlab.network.spanning_tree import logical_port
from netlab.network.state import NetworkState
from netlab.network.switching import _incoming_vlan


@dataclass(frozen=True, order=True)
class MacEntry:
    vlan: int
    address: str
    port: str  # short name: the port, or the port-channel it is bundled in
    secure: bool = False


def mac_table(state: NetworkState, switch: Switch) -> list[MacEntry]:
    entries: set[MacEntry] = set()
    for vlan in sorted(switch.vlans):
        for exit_place in _exits(state, switch, vlan, None):
            port = switch.get_interface(exit_place[1])
            learned_on = logical_port(state, switch, port).short_name
            secure = switch.is_secured(port)
            for address in _behind(state, exit_place, switch.node_id):
                entries.add(MacEntry(vlan, address, learned_on, secure))
    return sorted(entries)


def _behind(
    state: NetworkState, start: tuple[str, str, int | None], home: str
) -> set[str]:
    """The addresses a frame sent out of one port reaches, in breadth first order."""
    found: set[str] = set()
    # With each port, the ones port security may stop a frame at on its way back.
    waiting = [(start, (start[:2],))]
    seen: set[tuple[str, int]] = set()

    def hear(address: str, through: tuple[tuple[str, str], ...]) -> None:
        if not any(state.topology.refuses(*place, address) for place in through):
            found.add(address)

    while waiting:
        (node, name, tag), through = waiting.pop()
        far_end = state.connected_endpoint(node, name)
        if far_end is None or not state.interface_is_up(node, name):
            continue
        receiver = state.device(far_end.device)
        entry = receiver.get_interface(far_end.interface)
        if not isinstance(receiver, Switch):
            owners = [entry] if tag is None else [
                sub for sub in receiver.interfaces.values()
                if sub.parent == entry.name and sub.encapsulation_vlan == tag
            ]
            if owners:
                hear(receiver.mac_address(entry.name), through)
            continue
        vlan = _incoming_vlan(entry, tag)
        if vlan is None or receiver.node_id == home or (receiver.node_id, vlan) in seen:
            continue
        if not _open(state, receiver, entry.name, vlan):  # blocked: the frame stops here
            continue
        seen.add((receiver.node_id, vlan))
        svi = f"Vlan{vlan}"
        if svi in receiver.interfaces and state.interface_is_up(receiver.node_id, svi):
            hear(receiver.mac_address(svi), through)
        waiting.extend(
            (place, (*through, place[:2])) for place in _exits(state, receiver, vlan, entry.name)
        )
    return found


__all__ = ["MacEntry", "mac_table"]
