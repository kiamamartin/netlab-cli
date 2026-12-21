"""Check for the ``dhcp_snooping`` requirement."""

from __future__ import annotations

from netlab.core.errors import UnknownInterfaceError
from netlab.devices.interface import format_vlan_list, short_interface_name
from netlab.devices.switch import Switch
from netlab.grading.checks import CheckOutcome, _device
from netlab.network.state import NetworkState
from netlab.scenarios.schema import DhcpSnoopingRequirement


def check_dhcp_snooping(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when snooping is on for the VLANs but a port is trusted wrongly, or the reverse."""
    req: DhcpSnoopingRequirement = requirement  # type: ignore[assignment]
    switch = _device(state, req.device)
    vlans = format_vlan_list(req.vlans)
    trusted = ", ".join(short_interface_name(name) for name in req.trusted)
    expected = f"DHCP snooping on {req.device} for VLAN {vlans}" + (
        f", trusting {trusted}" if trusted else ""
    )
    if not isinstance(switch, Switch):
        return CheckOutcome.fail(expected, f"{req.device} is not a switch")
    fixes = []
    if not switch.dhcp_snooping:
        fixes.append("ip dhcp snooping")
    missing = sorted(set(req.vlans) - switch.dhcp_snooping_vlans)
    if missing:
        fixes.append(f"ip dhcp snooping vlan {format_vlan_list(missing)}")
    ports = []
    for name, wanted in [(n, True) for n in req.trusted] + [(n, False) for n in req.untrusted]:
        try:
            port = switch.get_interface(name)
        except UnknownInterfaceError:
            ports.append(f"{name} does not exist")
            continue
        if port.dhcp_snooping_trust != wanted:
            command = "ip dhcp snooping trust" if wanted else "no ip dhcp snooping trust"
            ports.append(f"on {port.short_name}: {command}")
    on = sorted(switch.dhcp_snooping_vlans) if switch.dhcp_snooping else []
    actual = (
        f"on for VLAN {format_vlan_list(on)}" if on else "off"
    ) + (f"; ports to change: {len(ports)}" if ports else "")
    if not fixes and not ports:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    detail = f"Configure on {req.device}: " + "; ".join([*fixes, *ports])
    if fixes and ports:
        return CheckOutcome.fail(expected, actual, detail=detail)
    return CheckOutcome.partial(expected, actual, fraction=0.5, detail=detail)


__all__ = ["check_dhcp_snooping"]
