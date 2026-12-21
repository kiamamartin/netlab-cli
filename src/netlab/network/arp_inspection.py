"""Dynamic ARP inspection: switches drop ARP that the DHCP snooping table does not back.

In a VLAN a switch inspects, ARP that comes in on an untrusted port passes
only if the switch's own snooping binding table has the sender on that port:
a host that leased its address by DHCP and is plugged into it. Everything else
is dropped, so a host that claims another's address, such as the gateway's,
cannot answer for it. Routers, other switches and hosts with a typed-in
address need a trusted port on the way. Bindings are per switch: on a trunk
from another switch, ARP from that switch's clients has none, so the trunk is
trusted too.
"""

from __future__ import annotations

from netlab.devices.base import Device
from netlab.devices.interface import Interface
from netlab.devices.switch import Switch
from netlab.network.dhcp_snooping import bindings
from netlab.network.state import NetworkState
from netlab.network.switching import segment_paths


def inspects(switch: Switch, vlan: int) -> bool:
    return vlan in switch.arp_inspection_vlans


def trusted(switch: Switch, name: str) -> bool:
    """A port is trusted, or the port-channel it belongs to is."""
    port = switch.get_interface(name)
    if port.arp_inspection_trust:
        return True
    if port.channel_group is None:
        return False
    bundle = f"Port-channel{port.channel_group}"
    return bundle in switch.interfaces and switch.get_interface(bundle).arp_inspection_trust


def anywhere(state: NetworkState) -> bool:
    """Whether any switch inspects ARP; without one nothing here applies."""
    return any(
        isinstance(device, Switch) and device.arp_inspection_vlans
        for device in state.topology.devices.values()
    )


def arp_dropped(
    state: NetworkState, sender: Device, interface: Interface, toward: tuple[str, str]
) -> str | None:
    """Why ARP from ``interface`` of ``sender`` never reaches ``toward``, if it does not."""
    way = segment_paths(state, sender, interface).get(toward, ())
    for node_id, name, vlan in way:
        switch = state.device(node_id)
        if not isinstance(switch, Switch) or not inspects(switch, vlan) or trusted(switch, name):
            continue
        if any(host is sender and port == name for host, port, _vlan in bindings(state, switch)):
            continue
        short = switch.get_interface(name).short_name
        why = (
            "DHCP snooping is off there" if not switch.dhcp_snooping
            or vlan not in switch.dhcp_snooping_vlans
            else "no DHCP snooping binding for it on that port"
        )
        return (
            f"dynamic ARP inspection on {node_id} drops the ARP of {sender.node_id} on "
            f"{short}: {why} (ip arp inspection trust on the way to routers and switches)"
        )
    return None


__all__ = ["anywhere", "arp_dropped", "inspects", "trusted"]
