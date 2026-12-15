"""Whether one device can reach another, worked out from configuration.

There is no packet simulation: a ping succeeds when a path exists there *and*
back. Each leg repeats two steps until it arrives:

1. **Routing** — the sending device picks an interface on a connected network,
   or a host falls back to its default gateway.
2. **Switching** — the frame is flooded through the VLAN from that interface to
   find who owns the next address.

Not modelled: static and dynamic routes, spanning tree (a loop is simply walked
once), DTP (a port with no mode set is an access port, decision B8) and proxy
ARP.
"""

from __future__ import annotations

from collections.abc import Iterator
from ipaddress import IPv4Address, IPv4Network

from netlab.core.enums import SwitchportMode, VlanStatus
from netlab.devices.base import Device
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.network.state import NetworkState


def can_ping(state: NetworkState, source: str, address: str | IPv4Address) -> bool:
    """Whether ``source`` gets an answer from ``address``."""
    target = IPv4Address(address)
    device = state.device(source)
    if _owns(state, device, target):
        return True
    leaving = _next_hop(state, device, target)
    if leaving is None:
        return False
    answering = _deliver(state, device, target)
    if answering is None:
        return False
    # The echo carries the address of the interface it left from.
    sender = leaving[0].ip_address
    assert sender is not None
    return _deliver(state, answering, sender) is device


def _deliver(state: NetworkState, device: Device, target: IPv4Address) -> Device | None:
    """Follow a packet from ``device``; returns the device that receives it."""
    visited: set[str] = set()
    while not _owns(state, device, target):
        if device.node_id in visited:  # a routing loop
            return None
        # Only routers pass on packets that are not their own.
        if visited and not isinstance(device, Router):
            return None
        visited.add(device.node_id)
        hop = _next_hop(state, device, target)
        if hop is None:
            return None
        interface, next_address = hop
        owners = [
            (node_id, name)
            for node_id, name in _segment(state, device, interface)
            if state.get_interface(node_id, name).ip_address == next_address
        ]
        if len(owners) != 1:  # nobody answers, or a duplicate address
            return None
        device = state.device(owners[0][0])
    return device


# --- Routing --------------------------------------------------------------------


def _addressed(state: NetworkState, device: Device) -> Iterator[tuple[Interface, IPv4Network]]:
    for name in device.interface_names:
        interface = device.get_interface(name)
        if interface.cidr is not None and state.interface_is_up(device.node_id, name):
            yield interface, IPv4Network(interface.cidr, strict=False)


def _owns(state: NetworkState, device: Device, address: IPv4Address) -> bool:
    return any(
        interface.ip_address == address for interface, _network in _addressed(state, device)
    )


def _connected(
    state: NetworkState, device: Device, address: IPv4Address
) -> Interface | None:
    """The interface whose network contains ``address``, most specific first."""
    matches = [
        (network.prefixlen, interface)
        for interface, network in _addressed(state, device)
        if address in network
    ]
    return max(matches, key=lambda match: match[0])[1] if matches else None


def _next_hop(
    state: NetworkState, device: Device, target: IPv4Address
) -> tuple[Interface, IPv4Address] | None:
    """``(outgoing interface, address to hand the packet to)``."""
    interface = _connected(state, device, target)
    if interface is not None:
        return interface, target
    if isinstance(device, Host) and device.default_gateway is not None:
        interface = _connected(state, device, device.default_gateway)
        if interface is not None:
            return interface, device.default_gateway
    return None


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


__all__ = ["can_ping"]
