"""Where a frame goes: flooding through switches, by VLAN and 802.1Q tag."""

from __future__ import annotations

from netlab.core.enums import SwitchportMode, VlanStatus
from netlab.devices.base import Device
from netlab.devices.interface import Interface
from netlab.devices.switch import Switch
from netlab.network.state import NetworkState


def _segment(
    state: NetworkState, device: Device, interface: Interface
) -> set[tuple[str, str]]:
    """Every other interface a frame sent from ``interface`` arrives at."""
    found: set[tuple[str, str]] = set()
    sender = device.mac_address(interface.name)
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
            if vlan is not None and not state.topology.refuses(
                receiver.node_id, port.name, sender
            ):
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
