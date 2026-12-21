"""Checks for ``dhcp_snooping`` and ``arp_inspection``: VLANs and trusted ports."""

from __future__ import annotations

from netlab.core.errors import UnknownInterfaceError
from netlab.devices.interface import format_vlan_list, short_interface_name
from netlab.devices.switch import Switch
from netlab.grading.checks import CheckOutcome, _device
from netlab.network.state import NetworkState
from netlab.scenarios.schema import ArpInspectionRequirement, DhcpSnoopingRequirement


def check_dhcp_snooping(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when snooping is on for the VLANs but a port is trusted wrongly, or the reverse."""
    req: DhcpSnoopingRequirement = requirement  # type: ignore[assignment]
    switch = _device(state, req.device)
    expected = _expected("DHCP snooping", req.device, req.vlans, req.trusted)
    if not isinstance(switch, Switch):
        return CheckOutcome.fail(expected, f"{req.device} is not a switch")
    fixes = []
    if not switch.dhcp_snooping:
        fixes.append("ip dhcp snooping")
    missing = sorted(set(req.vlans) - switch.dhcp_snooping_vlans)
    if missing:
        fixes.append(f"ip dhcp snooping vlan {format_vlan_list(missing)}")
    on = sorted(switch.dhcp_snooping_vlans) if switch.dhcp_snooping else []
    ports = _ports(switch, req.trusted, req.untrusted, "dhcp_snooping_trust",
                   "ip dhcp snooping trust")
    return _outcome(req.device, expected, on, fixes, ports)


def check_arp_inspection(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when the VLANs are inspected but a port is trusted wrongly, or the reverse."""
    req: ArpInspectionRequirement = requirement  # type: ignore[assignment]
    switch = _device(state, req.device)
    expected = _expected("Dynamic ARP inspection", req.device, req.vlans, req.trusted)
    if not isinstance(switch, Switch):
        return CheckOutcome.fail(expected, f"{req.device} is not a switch")
    missing = sorted(set(req.vlans) - switch.arp_inspection_vlans)
    fixes = [f"ip arp inspection vlan {format_vlan_list(missing)}"] if missing else []
    ports = _ports(switch, req.trusted, req.untrusted, "arp_inspection_trust",
                   "ip arp inspection trust")
    return _outcome(req.device, expected, sorted(switch.arp_inspection_vlans), fixes, ports)


def _expected(feature: str, device: str, vlans: list[int], trusted: list[str]) -> str:
    names = ", ".join(short_interface_name(name) for name in trusted)
    return f"{feature} on {device} for VLAN {format_vlan_list(vlans)}" + (
        f", trusting {names}" if names else ""
    )


def _ports(
    switch: Switch, trusted: list[str], untrusted: list[str], field: str, command: str
) -> list[str]:
    """What to change on each port that is trusted when it should not be, or the reverse."""
    changes = []
    for name, wanted in [(n, True) for n in trusted] + [(n, False) for n in untrusted]:
        try:
            port = switch.get_interface(name)
        except UnknownInterfaceError:
            changes.append(f"{name} does not exist")
            continue
        if getattr(port, field) != wanted:
            changes.append(f"on {port.short_name}: {'' if wanted else 'no '}{command}")
    return changes


def _outcome(
    device: str, expected: str, on: list[int], fixes: list[str], ports: list[str]
) -> CheckOutcome:
    actual = (f"on for VLAN {format_vlan_list(on)}" if on else "off") + (
        f"; ports to change: {len(ports)}" if ports else ""
    )
    if not fixes and not ports:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    detail = f"Configure on {device}: " + "; ".join([*fixes, *ports])
    if fixes and ports:
        return CheckOutcome.fail(expected, actual, detail=detail)
    return CheckOutcome.partial(expected, actual, fraction=0.5, detail=detail)


__all__ = ["check_arp_inspection", "check_dhcp_snooping"]
