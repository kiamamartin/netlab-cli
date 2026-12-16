"""Verification command renderers (doc §26).

Every ``show`` command is *rendered from the authoritative network state* —
never hard-coded. If a student changes the state, the output changes with it.
Renderers are pure functions over the state so the grading engine and future
backends can reuse them.
"""

from __future__ import annotations

from netlab.core.enums import SwitchportMode, TrunkEncapsulation
from netlab.core.errors import InvalidInputError
from netlab.devices.base import Device
from netlab.devices.interface import format_vlan_list
from netlab.devices.switch import Switch
from netlab.network.spanning_tree import blocked_vlans, logical_port
from netlab.network.state import NetworkState


def _effective_vlan(device: Device, interface_name: str) -> int:
    """The VLAN a port belongs to for ``show vlan brief`` purposes.

    Trunk ports appear under their native VLAN, everything else under its
    access VLAN (which defaults to 1 — so unconfigured ports appear under
    VLAN 1, as in real IOS).
    """
    interface = device.get_interface(interface_name)
    if interface.switchport_mode is SwitchportMode.TRUNK:
        return interface.native_vlan
    return interface.access_vlan


def show_vlan_brief(state: NetworkState, device: Device) -> str:
    """Render ``show vlan brief`` for a switch.

    On a non-switch the command is *invalid input*, not a domain error: raise
    the shared command error so the session renders the one canonical IOS
    format (``% Invalid input detected at '^' marker.`` + caret) instead of a
    bespoke string that contradicts the command reference. The caret sits
    under the first token after ``show`` (offset 5), where IOS puts it.
    """
    if not isinstance(device, Switch):
        raise InvalidInputError(
            f"show vlan brief is not available on {device.hostname}", position=5
        )
    lines = [
        "VLAN Name                             Status    Ports",
        "---- -------------------------------- --------- -------------------------------",
    ]
    port_of: dict[int, list[str]] = {}
    for name in device.interface_names:
        if "." in name or device.get_interface(name).is_virtual:
            continue  # only physical ports are members of a VLAN
        port_of.setdefault(_effective_vlan(device, name), []).append(
            device.get_interface(name).short_name
        )
    for vlan_id in sorted(device.vlans):
        vlan = device.vlans[vlan_id]
        ports = ", ".join(port_of.get(vlan_id, []))
        name = vlan.name or f"VLAN{vlan_id:04d}"
        lines.append(
            f"{vlan_id:<4} {name:<32} {vlan.status.value:<9} {ports}"
        )
    return "\n".join(lines)


def _is_bundled(state: NetworkState, switch: Switch, name: str) -> bool:
    """Whether a port is listed as part of its port-channel instead of by itself."""
    return logical_port(state, switch, switch.get_interface(name)).name != name


def show_interfaces_trunk(state: NetworkState, device: Device) -> str:
    """Render ``show interfaces trunk`` for a switch.

    Non-switch devices raise the canonical invalid-input error — see
    :func:`show_vlan_brief`.
    """
    if not isinstance(device, Switch):
        raise InvalidInputError(
            f"show interfaces trunk is not available on {device.hostname}", position=5
        )
    trunks = [
        name
        for name in device.interface_names
        if device.get_interface(name).switchport_mode is SwitchportMode.TRUNK
        and "." not in name
        and not (isinstance(device, Switch) and _is_bundled(state, device, name))
    ]
    if not trunks:
        return ""
    header = (
        "Port        Mode             Encapsulation  Status        Native vlan\n"
        "----------- ---------------- -------------- ------------- ------------"
    )
    first: list[str] = []
    for name in trunks:
        interface = device.get_interface(name)
        status = "trunking" if state.interface_is_up(device.node_id, name) else "down"
        if interface.trunk_encapsulation is TrunkEncapsulation.DOT1Q:
            admin_encapsulation = "802.1q"
        elif interface.trunk_encapsulation is TrunkEncapsulation.ISL:
            admin_encapsulation = "isl"
        else:
            admin_encapsulation = "negotiate"
        first.append(
            f"{interface.short_name:<11} {'on':<16} {admin_encapsulation:<14} {status:<13} "
            f"{interface.native_vlan}"
        )
    second_header = (
        "\nPort        Vlans allowed and active in management domain\n"
        "----------- --------------------------------------------------------"
    )
    second: list[str] = []
    third_header = (
        "\nPort        Vlans in spanning tree forwarding state and not pruned\n"
        "----------- --------------------------------------------------------"
    )
    third: list[str] = []
    for name in trunks:
        interface = device.get_interface(name)
        short = interface.short_name
        active = sorted(set(interface.allowed_vlans) & set(device.vlans))
        second.append(f"{short:<11} {format_vlan_list(active) or 'none'}")
        forwarding = set(active) - blocked_vlans(state, device, interface)
        third.append(f"{short:<11} {format_vlan_list(forwarding) or 'none'}")
    return "\n".join([header, *first, second_header, *second, third_header, *third])
