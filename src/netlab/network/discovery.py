"""CDP and LLDP neighbors, derived from the cables and each device's settings.

Both protocols speak only across one cable: a switch takes the advertisement
in and does not pass it on. Only routers and switches take part here; PCs and
servers do not run either protocol.

CDP needs ``cdp run`` on both devices and ``cdp enable`` on both ports. LLDP
goes one way at a time: a device lists a neighbor when the neighbor runs LLDP
and transmits on its port, and it runs LLDP itself and receives on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from netlab.devices.base import Device
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.network.state import NetworkState

Protocol = Literal["cdp", "lldp"]
PLATFORMS = {"router": "cisco ISR4321", "switch": "cisco WS-C2960-24TT-L"}
NAMES = {"cdp": "CDP", "lldp": "LLDP"}


@dataclass(frozen=True)
class Neighbor:
    """``device`` seen on ``local_port``, advertising from its ``remote_port``."""

    device: Router | Switch
    local_port: str
    remote_port: str


def _talks(device: Device) -> bool:
    return isinstance(device, Router | Switch)


def _cables(state: NetworkState, device: Device) -> list[tuple[str, Device, str]]:
    """(local port, neighbor, its port) for each cable from ``device`` to a router or switch."""
    found = []
    for name in device.interface_names:
        far = state.connected_endpoint(device.node_id, name)
        if far is None:
            continue
        other = state.device(far.device)
        if _talks(other):
            found.append((name, other, far.interface))
    return found


def _blocked(
    state: NetworkState, device: Device, port: str, other: Device, far: str, protocol: Protocol
) -> str | None:
    """Why ``device`` does not list ``other`` on ``port``, or None when it does."""
    assert isinstance(device, Router | Switch) and isinstance(other, Router | Switch)
    mine, theirs = device.get_interface(port), other.get_interface(far)
    if not state.interface_is_up(device.node_id, port):
        ends = f"{device.node_id} {mine.short_name} - {other.node_id} {theirs.short_name}"
        return f"the link {ends} is down"
    if protocol == "cdp":
        for who, iface in ((other, theirs), (device, mine)):
            if not who.discovery.cdp_run:
                return f"CDP is off on {who.node_id} (cdp run)"
            if not iface.cdp_enabled:
                return f"CDP is off on {who.node_id} {iface.short_name} (cdp enable)"
        return None
    if not other.discovery.lldp_run:
        return f"LLDP is off on {other.node_id} (lldp run)"
    if not theirs.lldp_transmit:
        return f"{other.node_id} {theirs.short_name} does not send LLDP (lldp transmit)"
    if not device.discovery.lldp_run:
        return f"LLDP is off on {device.node_id} (lldp run)"
    if not mine.lldp_receive:
        return f"{device.node_id} {mine.short_name} does not take LLDP in (lldp receive)"
    return None


def neighbors(state: NetworkState, device: Device, protocol: Protocol) -> list[Neighbor]:
    """The neighbors ``device`` lists in ``show cdp neighbors`` or ``show lldp neighbors``."""
    if not _talks(device):
        return []
    return [
        Neighbor(other, port, far)  # type: ignore[arg-type]
        for port, other, far in _cables(state, device)
        if _blocked(state, device, port, other, far, protocol) is None
    ]


def why_not_seen(state: NetworkState, device: Device, other: str, protocol: Protocol) -> str:
    """Why ``device`` does not list ``other``: the first reason on any cable between them."""
    cables = [c for c in _cables(state, device) if c[1].node_id == other]
    if not cables:
        return f"no cable runs between {device.node_id} and {other}"
    reasons = [_blocked(state, device, port, peer, far, protocol) for port, peer, far in cables]
    return next((reason for reason in reasons if reason), "")


def management_address(device: Router | Switch, port: str) -> str | None:
    """The address a neighbor shows: the port's own, else a VLAN interface's, else any."""
    own = device.get_interface(port)
    if own.ip_address is not None:
        return str(own.ip_address)
    ports = [device.get_interface(name) for name in device.interface_names]
    ports.sort(key=lambda iface: not iface.name.startswith("Vlan"))
    return next((str(iface.ip_address) for iface in ports if iface.ip_address is not None), None)


__all__ = [
    "NAMES",
    "PLATFORMS",
    "Neighbor",
    "Protocol",
    "management_address",
    "neighbors",
    "why_not_seen",
]
