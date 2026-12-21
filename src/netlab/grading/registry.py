"""Requirement → validator registry (doc §22).

Maps each discriminated requirement type from the scenario schema to its
deterministic validator. The registry is data, not logic: scenario authors
never write Python, and the engine never hard-codes scenario-specific checks.
"""

from __future__ import annotations

from collections.abc import Callable

from netlab.core.errors import GradingError
from netlab.grading.checks import (
    CheckOutcome,
    check_access_policy,
    check_access_vlan,
    check_connectivity,
    check_device_hardening,
    check_dhcp_client,
    check_etherchannel,
    check_host_gateway,
    check_host_ip,
    check_interface_mode,
    check_ip_address,
    check_nat_published,
    check_nat_source,
    check_ospf_area,
    check_ospf_neighbor,
    check_ospf_passive,
    check_ospf_route,
    check_port_security,
    check_remote_access,
    check_static_route,
    check_stp_edge,
    check_stp_root,
    check_subinterface_encapsulation,
    check_trunk_allowed_vlans,
    check_trunk_native_vlan,
    check_vlan_exists,
    check_vlan_name,
)
from netlab.grading.dhcp_snooping_checks import check_arp_inspection, check_dhcp_snooping
from netlab.grading.discovery_checks import check_discovery
from netlab.grading.hsrp_checks import check_hsrp
from netlab.grading.ipv6_checks import (
    check_ipv6_address,
    check_ipv6_autoconfig,
    check_ipv6_route,
)
from netlab.grading.monitoring_checks import check_ntp, check_snmp, check_syslog
from netlab.scenarios.schema import Requirement

ValidatorFn = Callable[[object, object], CheckOutcome]

_REGISTRY: dict[str, ValidatorFn] = {
    "vlan_exists": check_vlan_exists,
    "vlan_name": check_vlan_name,
    "interface_mode": check_interface_mode,
    "access_vlan": check_access_vlan,
    "trunk_native_vlan": check_trunk_native_vlan,
    "trunk_allowed_vlans": check_trunk_allowed_vlans,
    "ip_address": check_ip_address,
    "host_ip": check_host_ip,
    "host_gateway": check_host_gateway,
    "subinterface_encapsulation": check_subinterface_encapsulation,
    "static_route": check_static_route,
    "connectivity": check_connectivity,
    "access_policy": check_access_policy,
    "dhcp_client": check_dhcp_client,
    "ospf_neighbor": check_ospf_neighbor,
    "ospf_route": check_ospf_route,
    "ospf_passive": check_ospf_passive,
    "stp_root": check_stp_root,
    "stp_edge": check_stp_edge,
    "etherchannel": check_etherchannel,
    "port_security": check_port_security,
    "nat_source": check_nat_source,
    "nat_published": check_nat_published,
    "remote_access": check_remote_access,
    "device_hardening": check_device_hardening,
    "ipv6_address": check_ipv6_address,
    "ipv6_route": check_ipv6_route,
    "ipv6_autoconfig": check_ipv6_autoconfig,
    "hsrp": check_hsrp,
    "dhcp_snooping": check_dhcp_snooping,
    "arp_inspection": check_arp_inspection,
    "discovery": check_discovery,
    "ntp": check_ntp,
    "ospf_area": check_ospf_area,
    "syslog": check_syslog,
    "snmp": check_snmp,
}


def validator_for(requirement: Requirement) -> ValidatorFn:
    """Return the deterministic validator for ``requirement``'s type."""
    validator = _REGISTRY.get(requirement.type)
    if validator is None:
        raise GradingError(
            f"no validator registered for requirement type {requirement.type!r}"
        )
    return validator


def registered_types() -> tuple[str, ...]:
    """All requirement types the engine can grade (stable order)."""
    return tuple(sorted(_REGISTRY))


__all__ = ["registered_types", "validator_for"]
