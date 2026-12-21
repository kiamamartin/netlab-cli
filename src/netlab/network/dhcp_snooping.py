"""DHCP snooping: switches drop server messages that come in on untrusted ports.

A switch snoops a VLAN only with both ``ip dhcp snooping`` and
``ip dhcp snooping vlan``. Then an offer from a server is passed on only if it
came in on a trusted port: the way to the real server has to be trusted on
every snooping switch, and a server plugged into an access port is cut off.
Clients may ask from any port.
"""

from __future__ import annotations

from netlab.devices.host import Host
from netlab.devices.switch import Switch
from netlab.network.state import NetworkState
from netlab.network.switching import Entry


def snoops(switch: Switch, vlan: int) -> bool:
    return switch.dhcp_snooping and vlan in switch.dhcp_snooping_vlans


def trusted(switch: Switch, name: str) -> bool:
    """A port is trusted, or the port-channel it belongs to is."""
    port = switch.get_interface(name)
    if port.dhcp_snooping_trust:
        return True
    if port.channel_group is None:
        return False
    bundle = f"Port-channel{port.channel_group}"
    return bundle in switch.interfaces and switch.get_interface(bundle).dhcp_snooping_trust


def dropped_by(state: NetworkState, way: tuple[Entry, ...], server: str) -> str | None:
    """Why a snooping switch on ``way`` drops the offer of ``server``, if one does."""
    for node_id, name, vlan in way:
        switch = state.device(node_id)
        if isinstance(switch, Switch) and snoops(switch, vlan) and not trusted(switch, name):
            short = switch.get_interface(name).short_name
            return (
                f"DHCP snooping on {node_id} drops the offer of {server}: it comes in on "
                f"{short}, which is not trusted (ip dhcp snooping trust)"
            )
    return None


def bindings(state: NetworkState, switch: Switch) -> list[tuple[Host, str, int]]:
    """Hosts with a lease, on an untrusted port of a VLAN the switch snoops."""
    found = []
    for name in switch.interface_names:
        port = switch.get_interface(name)
        far_end = state.connected_endpoint(switch.node_id, name)
        if far_end is None or port.switchport_mode.value == "trunk":
            continue
        host = state.device(far_end.device)
        vlan = port.access_vlan
        if (
            isinstance(host, Host)
            and host.uses_dhcp
            and snoops(switch, vlan)
            and not trusted(switch, name)
            and host.get_interface(far_end.interface).ip_address is not None
        ):
            found.append((host, name, vlan))
    return found


__all__ = ["bindings", "dropped_by", "snoops", "trusted"]
