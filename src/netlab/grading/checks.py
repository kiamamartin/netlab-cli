"""Deterministic checks (doc §17, §22, §49).

A check compares one requirement against the authoritative
:class:`~netlab.network.state.NetworkState` — never against rendered CLI text
and never via an LLM. Each validator answers: what was expected, what actually
exists, did it pass, and why.

Validators return :class:`CheckOutcome` with an explicit earned-point split so
partial credit (doc §24) is decided by the check definition, not invented at
runtime. Pure functions over state: same state in, same outcome out.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from typing import Protocol

from netlab.core.enums import LinkStatus, SwitchportMode
from netlab.core.errors import GradingError, UnknownInterfaceError, UnknownVlanError
from netlab.devices.base import Device
from netlab.devices.host import Host
from netlab.devices.interface import Interface, format_vlan_list, short_interface_name
from netlab.devices.router import Router
from netlab.devices.switch import CHANNEL_PROTOCOLS, Switch
from netlab.network.dhcp import answering_server, leased_from, why_no_address
from netlab.network.ospf import (
    OspfRoute,
    ospf_interfaces,
    why_no_ospf_route,
    why_not_neighbors,
)
from netlab.network.reachability import (
    Traffic,
    can_ping,
    refused_by_access_class,
    remote_login,
    seen_as,
    stopped_by_access_list,
    why_not_at,
    why_unreachable,
)
from netlab.network.routing import active_static_routes, routing_table
from netlab.network.spanning_tree import priority_to_win, spanning_tree
from netlab.network.state import NetworkState
from netlab.scenarios.schema import (
    AccessPolicyRequirement,
    AccessVlanRequirement,
    ConnectivityRequirement,
    DeviceHardeningRequirement,
    DhcpClientRequirement,
    EtherChannelRequirement,
    HostGatewayRequirement,
    HostIpRequirement,
    InterfaceModeRequirement,
    IpAddressRequirement,
    NatPublishedRequirement,
    NatSourceRequirement,
    OspfAreaRequirement,
    OspfNeighborRequirement,
    OspfPassiveRequirement,
    OspfRouteRequirement,
    PortSecurityRequirement,
    RemoteAccessRequirement,
    StaticRouteRequirement,
    StpEdgeRequirement,
    StpRootRequirement,
    SubinterfaceEncapsulationRequirement,
    TrunkAllowedVlansRequirement,
    TrunkNativeVlanRequirement,
    VLANExistsRequirement,
    VLANNameRequirement,
    parse_traffic,
)


@dataclass(frozen=True)
class CheckOutcome:
    """Result of one check against state (doc: expected / actual / pass / why).

    ``earned_fraction`` is the fraction of the requirement's points awarded:
    ``1.0`` pass, ``0.0`` fail, anything between is explicit partial credit
    chosen by the check definition (doc §24) — never invented at runtime.
    """

    passed: bool
    expected: str
    actual: str
    earned_fraction: float = 1.0
    detail: str = ""

    @classmethod
    def fail(cls, expected: str, actual: str, detail: str = "") -> CheckOutcome:
        return cls(
            passed=False, expected=expected, actual=actual, earned_fraction=0.0, detail=detail
        )

    @classmethod
    def partial(cls, expected: str, actual: str, fraction: float, detail: str) -> CheckOutcome:
        return cls(
            passed=False,
            expected=expected,
            actual=actual,
            earned_fraction=fraction,
            detail=detail,
        )


class Validator(Protocol):
    """A check validates a requirement against authoritative state."""

    def __call__(self, state: NetworkState, requirement: object) -> CheckOutcome: ...


def _device(state: NetworkState, hostname: str) -> Device:
    try:
        return state.device(hostname)
    except Exception as exc:  # unknown device — loader validation prevents this
        raise GradingError(f"grading: unknown device {hostname!r}") from exc


def _without_cable(state: NetworkState, ref: str) -> NetworkState:
    """The same network with the cable at ``HOST:Interface`` pulled out."""
    changed = state.model_copy(deep=True)
    hostname, _, interface = ref.rpartition(":")
    link = changed.link_for(hostname, interface)
    if link is None:  # loader validation prevents this
        raise GradingError(f"grading: no cable at {ref!r}")
    link.status = LinkStatus.DOWN
    return changed


def _mode(mode: SwitchportMode) -> str:
    return "port mode not set" if mode is SwitchportMode.NONE else f"{mode.value} mode"


def _network(address: IPv4Address, prefix: int) -> IPv4Network:
    return IPv4Network((address, prefix), strict=False)


def _down_reason(state: NetworkState, hostname: str, name: str) -> str | None:
    """Why a configured interface carries no traffic, or ``None`` if it can.

    Interfaces without a cable (loopbacks, SVIs, ports the lab leaves
    unconnected) are only judged on being shut down: the student has no way to
    connect them.
    """
    device = _device(state, hostname)
    interface = device.get_interface(name)
    chain = [interface]
    if interface.parent is not None:
        chain.append(device.get_interface(interface.parent))
    for part in chain:
        if not part.admin_enabled:
            return f"{part.name} is shut down; configure: no shutdown"
    port = chain[-1].name
    if interface.channel_number is not None and not state.interface_is_up(hostname, port):
        return "no port is bundled in it; compare channel-group on both switches"
    far_end = state.connected_endpoint(hostname, port)
    if far_end is None or state.interface_is_up(hostname, port):
        return None
    if not state.get_interface(far_end.device, far_end.interface).admin_enabled:
        return (
            f"the other end of the link, {far_end.device} {far_end.interface}, "
            "is shut down"
        )
    for end, name in ((hostname, port), (far_end.device, far_end.interface)):
        if state.topology.err_disabled(end, name):
            return f"BPDU guard took {end} {name} down: there is a switch behind it"
        if state.topology.suspended(end, name):
            return f"{end} {name} is suspended: its settings differ from its port-channel"
        if state.topology.security_shutdown(end, name):
            return (
                f"port security took {end} {name} down: more addresses are behind it, "
                "or others, than it allows"
            )
    return "the link is down"


def _pass_if_up(
    state: NetworkState, hostname: str, name: str, expected: str, actual: str
) -> CheckOutcome:
    """Full credit for a correct interface that is up, half when it is down.

    Doc §25 lists a shut interface as a critical error: correct configuration
    that cannot pass traffic must not earn full credit.
    """
    reason = _down_reason(state, hostname, name)
    if reason is None:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    return CheckOutcome.partial(
        f"{expected} with the interface up", f"{actual} but down", fraction=0.5, detail=reason
    )


# --- Validators (one per requirement type) ---------------------------------------


def check_vlan_exists(state: NetworkState, requirement: object) -> CheckOutcome:
    req: VLANExistsRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Switch):
        return CheckOutcome.fail(
            f"VLAN {req.vlan_id} exists on {req.device}", f"{req.device} is not a switch"
        )
    try:
        vlan = device.get_vlan(req.vlan_id)
    except UnknownVlanError:
        return CheckOutcome.fail(
            f"VLAN {req.vlan_id} exists on {req.device}",
            "VLAN does not exist",
            detail=f"Create it with: vlan {req.vlan_id}",
        )
    if req.name is not None and vlan.name != req.name:
        return CheckOutcome.fail(
            f"named {req.name!r}",
            f"named {vlan.name!r}" if vlan.name else "unnamed",
            detail=f"Configure: vlan {req.vlan_id}, then name {req.name}",
        )
    return CheckOutcome(
        passed=True,
        expected=f"VLAN {req.vlan_id}",
        actual=f"VLAN {req.vlan_id} ({vlan.name or 'unnamed'})",
    )


def check_vlan_name(state: NetworkState, requirement: object) -> CheckOutcome:
    req: VLANNameRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Switch):
        return CheckOutcome.fail(
            f"VLAN {req.vlan_id} named {req.name!r}", f"{req.device} is not a switch"
        )
    try:
        vlan = device.get_vlan(req.vlan_id)
    except UnknownVlanError:
        return CheckOutcome.fail(
            f"VLAN {req.vlan_id} named {req.name!r}",
            "VLAN does not exist",
            detail=f"Create it with: vlan {req.vlan_id}",
        )
    if vlan.name != req.name:
        return CheckOutcome.fail(
            f"named {req.name!r}",
            f"named {vlan.name!r}" if vlan.name else "unnamed",
            detail=f"Configure: vlan {req.vlan_id}, then name {req.name}",
        )
    return CheckOutcome(passed=True, expected=req.name, actual=vlan.name)


def _switch_interface(
    state: NetworkState, hostname: str, interface: str
) -> tuple[Switch, object] | CheckOutcome:
    """Resolve the device+interface, or return a failing CheckOutcome."""
    device = _device(state, hostname)
    if not isinstance(device, Switch):
        return CheckOutcome.fail(
            f"{hostname} {interface} configured", f"{hostname} is not a switch"
        )
    try:
        return device, device.get_interface(interface)
    except UnknownInterfaceError:
        return CheckOutcome.fail(
            f"{hostname} {interface} exists", "interface does not exist",
            detail="Create it by putting ports in its channel group"
            if interface.startswith("Port-channel") else "",
        )


def check_interface_mode(state: NetworkState, requirement: object) -> CheckOutcome:
    req: InterfaceModeRequirement = requirement  # type: ignore[assignment]
    resolved = _switch_interface(state, req.device, req.interface)
    if isinstance(resolved, CheckOutcome):
        return resolved
    device, interface = resolved  # type: ignore[misc]
    expected_mode = SwitchportMode(req.mode)
    actual_mode: SwitchportMode = interface.switchport_mode  # type: ignore[attr-defined]
    if actual_mode is not expected_mode:
        if expected_mode is SwitchportMode.TRUNK and actual_mode is SwitchportMode.ACCESS:
            # Half-configured trunk: the student reached for trunking but the
            # port is still access — partial credit is explicit (doc §24).
            # A port still in default NONE mode earns nothing: absence of
            # configuration is not progress towards the requirement.
            return CheckOutcome.partial(
                _mode(expected_mode),
                _mode(actual_mode),
                fraction=0.5,
                detail="port is in access mode; 'switchport mode trunk' is missing",
            )
        return CheckOutcome.fail(
            _mode(expected_mode),
            _mode(actual_mode),
            detail=f"Configure: switchport mode {expected_mode.value}",
        )
    return _pass_if_up(
        state, req.device, req.interface, _mode(expected_mode), _mode(actual_mode)
    )


def check_access_vlan(state: NetworkState, requirement: object) -> CheckOutcome:
    req: AccessVlanRequirement = requirement  # type: ignore[assignment]
    resolved = _switch_interface(state, req.device, req.interface)
    if isinstance(resolved, CheckOutcome):
        return resolved
    device, interface = resolved  # type: ignore[misc]
    access_vlan: int = interface.access_vlan  # type: ignore[attr-defined]
    mode: SwitchportMode = interface.switchport_mode  # type: ignore[attr-defined]
    if access_vlan == req.vlan_id and mode is SwitchportMode.ACCESS:
        return _pass_if_up(
            state,
            req.device,
            req.interface,
            f"access VLAN {req.vlan_id}",
            f"access VLAN {access_vlan}",
        )
    if access_vlan == req.vlan_id:
        # Right VLAN, wrong mode: half the concept demonstrated (doc §24).
        return CheckOutcome.partial(
            f"access VLAN {req.vlan_id} in access mode",
            f"VLAN {access_vlan} assigned, {_mode(mode)}",
            fraction=0.5,
            detail="'switchport mode access' is missing",
        )
    return CheckOutcome.fail(
        f"access VLAN {req.vlan_id}",
        f"access VLAN {access_vlan}",
        detail=f"Configure: switchport access vlan {req.vlan_id}",
    )


def check_trunk_native_vlan(state: NetworkState, requirement: object) -> CheckOutcome:
    req: TrunkNativeVlanRequirement = requirement  # type: ignore[assignment]
    resolved = _switch_interface(state, req.device, req.interface)
    if isinstance(resolved, CheckOutcome):
        return resolved
    device, interface = resolved  # type: ignore[misc]
    native_vlan: int = interface.native_vlan  # type: ignore[attr-defined]
    mode: SwitchportMode = interface.switchport_mode  # type: ignore[attr-defined]
    if native_vlan == req.vlan_id and mode is SwitchportMode.TRUNK:
        return CheckOutcome(
            passed=True,
            expected=f"native VLAN {req.vlan_id}",
            actual=f"native VLAN {native_vlan}",
        )
    if mode is not SwitchportMode.TRUNK:
        # The port is not even a trunk: the native-VLAN requirement is
        # unmet regardless of the stored default (VLAN 1), so a fresh
        # unconfigured port must not earn points for doing nothing.
        return CheckOutcome.fail(
            f"native VLAN {req.vlan_id} on a trunk",
            _mode(mode),
            detail="configure trunking first: switchport mode trunk",
        )
    return CheckOutcome.fail(
        f"native VLAN {req.vlan_id}",
        f"native VLAN {native_vlan}",
        detail=f"Configure: switchport trunk native vlan {req.vlan_id}",
    )


def check_trunk_allowed_vlans(state: NetworkState, requirement: object) -> CheckOutcome:
    req: TrunkAllowedVlansRequirement = requirement  # type: ignore[assignment]
    resolved = _switch_interface(state, req.device, req.interface)
    if isinstance(resolved, CheckOutcome):
        return resolved
    device, interface = resolved  # type: ignore[misc]
    allowed: set[int] = set(interface.allowed_vlans)  # type: ignore[attr-defined]
    expected = set(req.vlans)
    mode: SwitchportMode = interface.switchport_mode  # type: ignore[attr-defined]
    if mode is not SwitchportMode.TRUNK:
        # An unpruned default list on a non-trunk port demonstrates nothing;
        # the default all-VLAN allowed list must not earn partial credit.
        return CheckOutcome.fail(
            f"VLANs {format_vlan_list(expected)} allowed on a trunk",
            _mode(mode),
            detail="configure trunking first: switchport mode trunk",
        )
    if expected <= allowed:
        extra = sorted(allowed - expected)
        if not extra:
            return CheckOutcome(
                passed=True,
                expected=f"VLANs {format_vlan_list(expected)} allowed",
                actual=f"VLANs {format_vlan_list(allowed)} allowed",
            )
        # Unpruned superset (e.g. the default 1-4094 trunk): the required
        # VLANs flow but the list was never pruned. Explicit fixed fraction
        # (doc §24) — deliberately not a ratio, which would round 2/4094
        # to zero and silently turn a partial into a fail.
        return CheckOutcome.partial(
            f"only VLANs {format_vlan_list(expected)} allowed",
            f"VLANs {format_vlan_list(allowed)} allowed",
            fraction=0.5,
            detail="prune the allowed list: switchport trunk allowed vlan "
            + ",".join(str(v) for v in sorted(expected)),
        )
    missing = format_vlan_list(expected - allowed)
    return CheckOutcome.fail(
        f"VLANs {format_vlan_list(expected)} allowed",
        f"VLANs {format_vlan_list(allowed)} allowed" if allowed else "no VLANs allowed",
        detail=f"VLANs missing from the list; configure: "
        f"switchport trunk allowed vlan add {missing}",
    )


def check_ip_address(state: NetworkState, requirement: object) -> CheckOutcome:
    req: IpAddressRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    try:
        interface = device.get_interface(req.interface)
    except UnknownInterfaceError:
        return CheckOutcome.fail(
            f"{req.device} {req.interface} is {req.address}/{req.prefix}",
            "interface does not exist",
            detail="Create the subinterface first: interface "
            + req.interface,
        )
    if not interface.has_ip:
        return CheckOutcome.fail(
            f"{req.address}/{req.prefix}",
            "no address configured",
            detail=f"Configure: ip address {req.address} "
            f"{_network(req.address, req.prefix).netmask}",
        )
    actual = f"{interface.ip_address}/{interface.prefix_length}"
    if interface.ip_address != req.address or interface.prefix_length != req.prefix:
        # Address on the right subnet but wrong host part earns partial
        # credit; everything else is a clean fail (wrong subnet is critical).
        if (
            interface.ip_address is not None
            and interface.prefix_length == req.prefix
            and interface.ip_address in _network(req.address, req.prefix)
        ):
            return CheckOutcome.partial(
                f"{req.address}/{req.prefix}",
                actual,
                fraction=0.5,
                detail="correct subnet, wrong host address",
            )
        return CheckOutcome.fail(
            f"{req.address}/{req.prefix}",
            actual,
            detail=f"Configure: ip address {req.address} "
            f"{_network(req.address, req.prefix).netmask}",
        )
    return _pass_if_up(
        state, req.device, req.interface, f"{req.address}/{req.prefix}", actual
    )


def check_subinterface_encapsulation(state: NetworkState, requirement: object) -> CheckOutcome:
    req: SubinterfaceEncapsulationRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    try:
        interface = device.get_interface(req.interface)
    except UnknownInterfaceError:
        return CheckOutcome.fail(
            f"{req.interface} encapsulates 802.1Q VLAN {req.vlan_id}",
            "subinterface does not exist",
            detail=f"Configure: interface {req.interface} then encapsulation dot1q {req.vlan_id}",
        )
    if interface.encapsulation_vlan is None:
        return CheckOutcome.fail(
            f"802.1Q VLAN {req.vlan_id}",
            "no encapsulation configured",
            detail=f"Configure: encapsulation dot1q {req.vlan_id}",
        )
    if interface.encapsulation_vlan != req.vlan_id:
        return CheckOutcome.fail(
            f"802.1Q VLAN {req.vlan_id}",
            f"802.1Q VLAN {interface.encapsulation_vlan}",
            detail=f"Configure: encapsulation dot1q {req.vlan_id}",
        )
    return CheckOutcome(
        passed=True,
        expected=f"dot1q {req.vlan_id}",
        actual=f"dot1q {interface.encapsulation_vlan}",
    )


def check_host_ip(state: NetworkState, requirement: object) -> CheckOutcome:
    req: HostIpRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Host):
        return CheckOutcome.fail(
            f"{req.device} {req.interface} is {req.address}/{req.prefix}",
            f"{req.device} is not an end host",
        )
    try:
        interface = device.get_interface(req.interface)
    except UnknownInterfaceError:
        return CheckOutcome.fail(
            f"{req.device} {req.interface} is {req.address}/{req.prefix}",
            "interface does not exist",
        )
    if not interface.has_ip:
        return CheckOutcome.fail(
            f"{req.address}/{req.prefix}",
            "no address configured",
            detail=f"Configure from EXEC: ip address {req.address} "
            f"{_network(req.address, req.prefix).netmask}",
        )
    actual = f"{interface.ip_address}/{interface.prefix_length}"
    if interface.ip_address != req.address or interface.prefix_length != req.prefix:
        return CheckOutcome.fail(
            f"{req.address}/{req.prefix}",
            actual,
            detail=f"Configure: ip address {req.address} "
            f"{_network(req.address, req.prefix).netmask}",
        )
    return _pass_if_up(
        state, req.device, req.interface, f"{req.address}/{req.prefix}", actual
    )


def check_host_gateway(state: NetworkState, requirement: object) -> CheckOutcome:
    req: HostGatewayRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Host):
        return CheckOutcome.fail(
            f"{req.device} default gateway {req.gateway}", f"{req.device} is not an end host"
        )
    if device.default_gateway is None:
        return CheckOutcome.fail(
            f"default gateway {req.gateway}",
            "no gateway configured",
            detail=f"Configure: ip default-gateway {req.gateway}",
        )
    if device.default_gateway != req.gateway:
        return CheckOutcome.fail(
            f"default gateway {req.gateway}",
            f"default gateway {device.default_gateway}",
            detail=f"Configure: ip default-gateway {req.gateway}",
        )
    return CheckOutcome(
        passed=True,
        expected=str(req.gateway),
        actual=str(device.default_gateway),
    )


def check_static_route(state: NetworkState, requirement: object) -> CheckOutcome:
    req: StaticRouteRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = f"route to {req.network} via {req.next_hop}"
    if not isinstance(device, Router):
        return CheckOutcome.fail(expected, f"{req.device} is not a router")
    configured = [r for r in device.static_routes if r.network == req.network]

    def in_use(network: NetworkState) -> bool:
        router = network.device(req.device)
        assert isinstance(router, Router)
        return any(
            (r.network, r.next_hop) == (req.network, req.next_hop)
            for r in active_static_routes(network, router)
        )

    if any(r.next_hop == req.next_hop for r in configured):
        if req.without is not None:
            expected += f", only when the cable at {req.without.ref} is gone"
            if in_use(state):
                return CheckOutcome.partial(
                    expected, "in use all the time", fraction=0.5,
                    detail="Remove this route and add it again with a higher distance than "
                    f"the normal one: ip route {req.network.network_address} "
                    f"{req.network.netmask} {req.next_hop} 10",
                )
            if in_use(_without_cable(state, req.without.ref)):
                return CheckOutcome(passed=True, expected=expected, actual=expected)
        elif in_use(state):
            return CheckOutcome(passed=True, expected=expected, actual=expected)
        # As for a correct interface that is down: half.
        return CheckOutcome.partial(
            f"{expected} in the routing table",
            "configured but not in use",
            fraction=0.5,
            detail=f"check that {req.device} can reach {req.next_hop} and that no other "
            f"route to {req.network} is preferred",
        )
    command = f"ip route {req.network.network_address} {req.network.netmask} {req.next_hop}"
    if configured:
        wrong = ", ".join(str(r.next_hop) for r in configured)
        return CheckOutcome.fail(
            expected,
            f"route to {req.network} via {wrong}",
            detail=f"Remove the wrong route with no ip route, then configure: {command}",
        )
    return CheckOutcome.fail(
        expected, f"no route to {req.network}", detail=f"Configure: {command}"
    )


def check_connectivity(state: NetworkState, requirement: object) -> CheckOutcome:
    req: ConnectivityRequirement = requirement  # type: ignore[assignment]
    for hostname in (req.source, req.destination):
        _device(state, hostname)
    expected = f"{req.source} can reach {req.destination}"
    if req.without is not None:
        expected += f" with the cable at {req.without.ref} pulled out"
        state = _without_cable(state, req.without.ref)
    if req.ipv6:
        from netlab.grading.ipv6_checks import why_no_ipv6_reply

        expected += " by IPv6"
        reason = why_no_ipv6_reply(state, req.source, req.destination)
    else:
        reason = why_unreachable(state, req.source, req.destination)
    if reason is not None:
        return CheckOutcome.fail(expected, "no reply", detail=reason)
    return CheckOutcome(passed=True, expected=expected, actual="replies received")


def check_access_policy(state: NetworkState, requirement: object) -> CheckOutcome:
    """Full credit when exactly the named traffic is stopped, half when partly.

    Traffic that fails for another reason than an access list earns nothing:
    a broken network is not a policy.
    """
    req: AccessPolicyRequirement = requirement  # type: ignore[assignment]
    for hostname in (req.source, req.destination):
        _device(state, hostname)
    ends = (state, req.source, req.destination)
    deny = [Traffic(*parse_traffic(text)) for text in req.deny]
    allow = [Traffic(*parse_traffic(text)) for text in req.allow]

    def names(traffic: list[Traffic]) -> str:
        return ", ".join(str(item) for item in traffic)

    stopped = [item for item in deny if stopped_by_access_list(*ends, item)]
    let_through = [item for item in deny if why_unreachable(*ends, item) is None]
    broken = [item for item in deny if item not in stopped and item not in let_through]
    missing = [item for item in allow if why_unreachable(*ends, item) is not None]

    expected = f"{names(deny)} stopped by an access list"
    if allow:
        expected += f"; {names(allow)} allowed"
    found: list[str] = []
    advice: list[str] = []
    if let_through:
        found.append(f"{names(let_through)} gets through")
        advice.append(
            f"no access list on the way stops {names(let_through)} "
            f"from {req.source} to {req.destination}"
        )
    if broken:
        found.append(f"{names(broken)} fails, but not because of an access list")
        advice.append(str(why_unreachable(*ends, broken[0])))
    if missing:
        found.append(f"{names(missing)} does not get through")
        advice.append(str(why_unreachable(*ends, missing[0])))
    if not found:
        return CheckOutcome(passed=True, expected=expected, actual=expected)
    actual, detail = "; ".join(found), "; ".join(advice)
    if not stopped:
        return CheckOutcome.fail(expected, actual, detail=detail)
    return CheckOutcome.partial(expected, actual, fraction=0.5, detail=detail)


def check_dhcp_client(state: NetworkState, requirement: object) -> CheckOutcome:
    """Full credit for a correct lease, half for one with a wrong setting."""
    req: DhcpClientRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = f"address {req.first_address} to {req.last_address}, gateway {req.gateway}"
    if req.dns_server is not None:
        expected += f", DNS server {req.dns_server}"
    if not isinstance(device, Host):
        return CheckOutcome.fail(expected, f"{req.device} is not an end host")
    interface = next(iter(device.interfaces.values()), None)
    renew = f"run ip address dhcp on {req.device}"
    if interface is None or not device.uses_dhcp or interface.ip_address is None:
        has_static = interface is not None and interface.has_ip
        reason = why_no_address(state, device, interface) if interface is not None else None
        return CheckOutcome.fail(
            f"{expected} from DHCP",
            "address configured by hand" if has_static else "no address",
            detail=reason or f"an address is available; {renew}",
        )
    if req.server is not None:
        server = leased_from(state, device)
        if server is None or server.node_id != req.server:
            return CheckOutcome.fail(
                f"{expected} from {req.server}",
                f"a lease from {server.node_id if server else 'no server'}",
                detail=_why_other_server(state, device, interface, req.server, renew),
            )
    wrong: list[str] = []
    advice: list[str] = []
    if not req.first_address <= interface.ip_address <= req.last_address:
        wrong.append(f"address {interface.ip_address}")
        advice.append("the pool's network and the excluded addresses")
    if device.default_gateway != req.gateway:
        wrong.append(f"gateway {device.default_gateway or 'not set'}")
        advice.append(f"default-router {req.gateway}")
    if req.dns_server not in (None, device.dns_server):
        wrong.append(f"DNS server {device.dns_server or 'not set'}")
        advice.append(f"dns-server {req.dns_server}")
    if wrong:
        return CheckOutcome.partial(
            expected, ", ".join(wrong), fraction=0.5,
            detail=f"Check {' and '.join(advice)} in the DHCP configuration, then {renew}",
        )
    return CheckOutcome(
        passed=True, expected=expected, actual=f"address {interface.ip_address} from DHCP"
    )


def _why_other_server(
    state: NetworkState, host: Host, interface: Interface, wanted: str, renew: str
) -> str:
    """What a renewal would bring: the right lease, another server's, or none."""
    now = answering_server(state, host, interface)
    if isinstance(now, str):
        return f"A renewal gets no answer now: {now}"
    if now.node_id == wanted:
        return f"{wanted} answers now; {renew}"
    return (
        f"{now.node_id} answers first, being nearer to {host.node_id}; DHCP snooping on the "
        f"switches drops offers that come in on untrusted ports. Then {renew}"
    )


def check_ospf_neighbor(state: NetworkState, requirement: object) -> CheckOutcome:
    req: OspfNeighborRequirement = requirement  # type: ignore[assignment]
    device, other = _device(state, req.device), _device(state, req.neighbor)
    expected = f"{req.device} and {req.neighbor} are OSPF neighbours"
    if not isinstance(device, Router) or not isinstance(other, Router):
        return CheckOutcome.fail(expected, "not two routers")
    reason = why_not_neighbors(state, device, other)
    if reason is not None:
        return CheckOutcome.fail(expected, "not neighbours", detail=reason)
    return CheckOutcome(passed=True, expected=expected, actual=expected)


def check_ospf_route(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half if the network is learned, but not only by the path asked for."""
    req: OspfRouteRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = f"{req.network} learned by OSPF"
    if req.next_hop is not None:
        expected += f" via {req.next_hop}"
    if not isinstance(device, Router):
        return CheckOutcome.fail(expected, f"{req.device} is not a router")
    routes = [r for r in routing_table(state, device) if r.network == req.network]
    hops = sorted(r.next_hop for r in routes if isinstance(r, OspfRoute))
    if not hops:
        if routes:
            return CheckOutcome.fail(
                expected, "a static route is used instead",
                detail=f"Remove it: no ip route {req.network.network_address} "
                f"{req.network.netmask}",
            )
        reason = why_no_ospf_route(state, device, req.network.network_address)
        if device.ospf is None:
            reason = f"{req.device} does not run OSPF"
        return CheckOutcome.fail(
            expected, "not in the routing table",
            detail=reason or f"no router that {req.device} hears by OSPF has this network",
        )
    actual = f"{req.network} learned by OSPF via {' and '.join(str(hop) for hop in hops)}"
    inter = any(isinstance(r, OspfRoute) and r.inter_area for r in routes)
    if req.inter_area is not None and inter != req.inter_area:
        kind = "from another area (O IA)" if inter else "from its own area (O)"
        return CheckOutcome.partial(
            expected, f"{actual}, {kind}", fraction=0.5,
            detail=(
                f"{req.network} should be in another area than {req.device}: put it in its own "
                "area with network ... area N, behind an area border router"
                if req.inter_area else
                f"{req.network} should be in an area {req.device} is in itself"
            ),
        )
    if req.next_hop is not None and hops != [req.next_hop]:
        return CheckOutcome.partial(
            expected, actual, fraction=0.5,
            detail="The path with the lowest total cost wins. Change a cost with "
            "ip ospf cost on the interface that sends the traffic",
        )
    return CheckOutcome(passed=True, expected=expected, actual=actual)


def check_ospf_area(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when some of the interfaces are in their area, nothing when none are."""
    req: OspfAreaRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = ", ".join(
        f"{short_interface_name(name)} in area {area}" for name, area in req.areas.items()
    )
    if not isinstance(device, Router):
        return CheckOutcome.fail(expected, f"{req.device} is not a router")
    taking_part = {
        interface.name: area for interface, area in ospf_interfaces(state, device)
    }
    found, wrong = [], []
    for name, area in req.areas.items():
        short = short_interface_name(name)
        if name not in taking_part:
            found.append(f"{short} not in OSPF")
            wrong.append(f"{short}: no network statement on {req.device} covers it, or it is down")
        else:
            found.append(f"{short} in area {taking_part[name]}")
            if taking_part[name] != area:
                wrong.append(f"{short} is in area {taking_part[name]}: network ... area {area}")
    actual = ", ".join(found)
    if not wrong:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    detail = f"On {req.device}: " + "; ".join(wrong)
    if len(wrong) == len(req.areas):
        return CheckOutcome.fail(expected, actual, detail=detail)
    return CheckOutcome.partial(expected, actual, fraction=0.5, detail=detail)


def check_ospf_passive(state: NetworkState, requirement: object) -> CheckOutcome:
    req: OspfPassiveRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = f"{req.device} {req.interface} takes part in OSPF as a passive interface"
    if not isinstance(device, Router) or device.ospf is None:
        return CheckOutcome.fail(
            expected, f"{req.device} does not run OSPF",
            detail="Start it with router ospf and a network statement",
        )
    if req.interface not in {i.name for i, _area in ospf_interfaces(state, device)}:
        return CheckOutcome.fail(
            expected, "the interface does not take part in OSPF",
            detail="Cover its address with a network statement, and check that it is up",
        )
    if req.interface not in device.ospf.passive:
        return CheckOutcome.fail(
            expected, "the interface looks for neighbours",
            detail=f"Configure under router ospf: passive-interface {req.interface}",
        )
    return CheckOutcome(passed=True, expected=expected, actual=expected)


def check_stp_root(state: NetworkState, requirement: object) -> CheckOutcome:
    """Nothing for a switch that is only the root because nobody chose one."""
    req: StpRootRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = f"{req.device} is chosen as the root of VLAN {req.vlan_id}"
    tree = spanning_tree(state, device, req.vlan_id) if isinstance(device, Switch) else None
    if not isinstance(device, Switch) or tree is None:
        return CheckOutcome.fail(
            expected, f"{req.device} has no working port in VLAN {req.vlan_id}",
            detail=f"Check that VLAN {req.vlan_id} exists and that a port carries it",
        )
    command = f"Configure on {req.device}: spanning-tree vlan {req.vlan_id} root primary"
    if not tree.is_root and priority_to_win(state, device, req.vlan_id) is None:
        # ``root primary`` would be refused.
        command = (
            f"{tree.root_switch} has a very low priority. Configure there: "
            f"no spanning-tree vlan {req.vlan_id} priority"
        )
    if not tree.is_root:
        return CheckOutcome.fail(expected, f"the root is {tree.root_switch}", detail=command)
    if req.vlan_id not in device.stp_priorities:
        return CheckOutcome.fail(
            expected, "it is the root, but only by its address", detail=command
        )
    return CheckOutcome(passed=True, expected=expected, actual=expected)


def check_stp_edge(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half with only one of PortFast and BPDU guard."""
    req: StpEdgeRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    expected = f"{req.interface} has PortFast and BPDU guard"
    if not isinstance(device, Switch):
        return CheckOutcome.fail(expected, f"{req.device} is not a switch")
    port = device.get_interface(req.interface)
    fast, guarded = device.is_portfast(port), device.has_bpdu_guard(port)
    if fast and guarded:
        return CheckOutcome(passed=True, expected=expected, actual=expected)
    missing = [
        command
        for present, command in (
            (fast, "spanning-tree portfast"),
            (guarded, "spanning-tree bpduguard enable"),
        )
        if not present
    ]
    detail = f"Configure on the interface: {' and '.join(missing)}"
    if not fast and not guarded:
        return CheckOutcome.fail(expected, "neither is on", detail=detail)
    only = "PortFast" if fast else "BPDU guard"
    return CheckOutcome.partial(expected, f"only {only} is on", fraction=0.5, detail=detail)


def check_etherchannel(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half for a bundle that lacks a port or uses another protocol."""
    req: EtherChannelRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Switch):
        return CheckOutcome.fail("ports bundled", f"{req.device} is not a switch")
    ports = [device.get_interface(name) for name in req.interfaces]
    names = " and ".join(port.short_name for port in ports)
    how = {"lacp": " by LACP", "pagp": " by PAgP", "static": " without a protocol"}
    expected = f"{names} bundled into one link{how.get(req.protocol or '', '')}"
    modes = {None: "active", "lacp": "active", "pagp": "desirable", "static": "on"}
    advice = (
        f"Configure on each port, here and at the other end: channel-group <n> mode "
        f"{modes[req.protocol]}"
    )
    bundles = {
        group: [p.name for p in ports if p.name in state.topology.bundled_ports(req.device, group)]
        for group in device.channel_groups
    }
    best = max(bundles.values(), key=len, default=[])
    if not best:
        suspended = [p.short_name for p in ports if device.is_suspended(p)]
        if suspended:
            return CheckOutcome.fail(
                expected, f"{', '.join(suspended)} suspended",
                detail="Make the trunk settings of the port the same as on its port-channel",
            )
        grouped = any(p.channel_group is not None for p in ports)
        return CheckOutcome.fail(
            expected,
            "in a channel group, but not bundled" if grouped else "separate links",
            detail=f"The modes at both ends have to go together. {advice}" if grouped else advice,
        )
    if len(best) < len(ports):
        left_out = ", ".join(p.short_name for p in ports if p.name not in best)
        return CheckOutcome.partial(
            expected, f"{left_out} is not in the bundle", fraction=0.5,
            detail=f"{advice}. The port must be up, and its settings the same as the others",
        )
    used = CHANNEL_PROTOCOLS[ports[0].channel_mode or "on"]
    if req.protocol is not None and used != CHANNEL_PROTOCOLS[modes[req.protocol]]:
        found = "without a protocol" if used == "-" else f"by {used}"
        return CheckOutcome.partial(
            expected, f"bundled {found}", fraction=0.5,
            detail=f"Take the ports out with no channel-group first. {advice}",
        )
    return CheckOutcome(passed=True, expected=expected, actual=expected)


def check_port_security(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when port security is on, but with another setting or with the port down."""
    req: PortSecurityRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Switch):
        return CheckOutcome.fail("port security on", f"{req.device} is not a switch")
    port = device.get_interface(req.interface)
    command = "switchport port-security"
    typed_in = [a for a, kind in port.secure_addresses.items() if kind == "static"]
    # Each setting asked for: how it reads, whether it is right, what is there, the fix.
    settings: list[tuple[str, bool, str, str]] = []
    if req.maximum is not None:
        settings.append((
            f"at most {req.maximum}", port.secure_maximum == req.maximum,
            f"at most {port.secure_maximum}", f"{command} maximum {req.maximum}",
        ))
    if req.violation is not None:
        settings.append((
            f"violation {req.violation}", port.secure_violation == req.violation,
            f"violation {port.secure_violation}", f"{command} violation {req.violation}",
        ))
    if req.sticky is not None:
        settings.append((
            "sticky addresses" if req.sticky else "no sticky addresses",
            port.secure_sticky == req.sticky,
            "sticky addresses" if port.secure_sticky else "no sticky addresses",
            f"{'' if req.sticky else 'no '}{command} mac-address sticky",
        ))
    if req.host is not None:
        host = _device(state, req.host)
        address = host.mac_address(next(iter(host.interfaces)))
        settings.append((
            f"the address of {req.host} typed in", typed_in == [address],
            f"{', '.join(typed_in) or 'no address'} typed in",
            f"{command} mac-address {address}, and no other address",
        ))
    expected = ", ".join([f"{req.interface} has port security", *(s[0] for s in settings)])
    if not device.is_secured(port):
        actual = "only prepared; port security is off" if port.port_security else "it is off"
        if port.switchport_mode is not SwitchportMode.ACCESS:
            advice = f"switchport mode access, and then {command}"
        else:
            advice = f"{command}, without anything behind it"
        return CheckOutcome.fail(expected, actual, detail=f"Configure on the interface: {advice}")
    wrong = [setting for setting in settings if not setting[1]]
    if wrong:
        return CheckOutcome.partial(
            expected, ", ".join(setting[2] for setting in wrong), fraction=0.5,
            detail=f"Configure on the interface: {'; '.join(setting[3] for setting in wrong)}",
        )
    return _pass_if_up(state, req.device, req.interface, expected, expected)


def check_nat_source(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half if the address is translated, but to another one than asked for."""
    req: NatSourceRequirement = requirement  # type: ignore[assignment]
    last = req.last_address or req.first_address
    wanted = str(req.first_address)
    if last != req.first_address:
        wanted += f" to {last}"
    expected = f"{req.destination} sees {req.source} as {wanted}"
    seen, reason = seen_as(state, req.source, req.destination)
    if not seen:
        return CheckOutcome.fail(expected, "no traffic arrives", detail=reason or "")
    actual = f"{req.destination} sees {req.source} as {' and '.join(str(a) for a in seen)}"
    if all(req.first_address <= address <= last for address in seen):
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    own = {i.ip_address for i in _device(state, req.source).interfaces.values()}
    if own & set(seen):
        return CheckOutcome.fail(
            expected, actual, detail=reason or "no router on the way translates addresses"
        )
    return CheckOutcome.partial(
        expected, actual, fraction=0.5,
        detail="Translated, but to another address: check which ip nat inside source "
        "command covers this host, and its pool or interface",
    )


def check_nat_published(state: NetworkState, requirement: object) -> CheckOutcome:
    req: NatPublishedRequirement = requirement  # type: ignore[assignment]
    _device(state, req.source), _device(state, req.destination)
    expected = f"{req.source} can reach {req.destination} at {req.address}"
    reason = why_not_at(state, req.source, req.address, req.destination)
    if reason is not None:
        return CheckOutcome.fail(expected, "no reply", detail=reason)
    return CheckOutcome(passed=True, expected=expected, actual="replies received")


def check_remote_access(state: NetworkState, requirement: object) -> CheckOutcome:
    """Refused only counts if the vty lines refuse while the device still answers."""
    req: RemoteAccessRequirement = requirement  # type: ignore[assignment]
    _device(state, req.source)
    destination = _device(state, req.destination)
    who = f" as {req.username}" if req.username else ""
    if req.allowed:
        expected = f"{req.source} signs in to {req.destination} by {req.protocol}{who}"
        connected, why = remote_login(state, req.source, req.address, req.protocol, req.username)
        if connected and why == req.destination:
            return CheckOutcome(passed=True, expected=expected, actual=expected)
        actual = "no answer" if connected is None else "refused"
        if connected:
            actual, why = "another device answers", f"{why} has the address {req.address}"
        return CheckOutcome.fail(expected, actual, detail=why)
    expected = f"{req.destination} refuses {req.protocol} from {req.source}, and still answers"
    if not can_ping(state, req.source, req.address):
        return CheckOutcome.fail(
            expected, f"{req.address} does not answer at all",
            detail="Cutting the device off does not protect it: it must stay reachable",
        )
    management = getattr(destination, "management", None)
    if management is not None and req.protocol not in management.vty.transport:
        return CheckOutcome(passed=True, expected=expected, actual=expected)
    if refused_by_access_class(state, req.source, req.address, req.protocol):
        return CheckOutcome(passed=True, expected=expected, actual=expected)
    other = "ssh" if req.protocol == "telnet" else "telnet"
    return CheckOutcome.fail(
        expected, f"the vty lines still accept {req.protocol} from {req.source}",
        detail=f"Configure on the vty lines of {req.destination}: transport input {other}, "
        f"or access-class with an access list that denies {req.source}",
    )


def check_device_hardening(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when some of the settings asked for are there, nothing without any."""
    req: DeviceHardeningRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    if not isinstance(device, Router | Switch):
        return CheckOutcome.fail("protected", f"{req.device} is not a router or switch")
    management = device.management
    console = management.console
    console_ok = (console.login == "line" and console.password is not None) or (
        console.login == "local" and bool(management.users)
    )
    # Each setting asked for: how it reads, whether it is there, the fix.
    settings: list[tuple[str, bool, str]] = []
    if req.enable_secret:
        settings.append((
            "an enable secret", management.enable_secret is not None, "enable secret <password>",
        ))
    if req.password_encryption:
        settings.append((
            "passwords encrypted", management.password_encryption,
            "service password-encryption",
        ))
    if req.console_login:
        settings.append((
            "a password on the console", console_ok,
            "line console 0, then password <password> and login",
        ))
    if req.ssh_version == 2:
        settings.append((
            "SSH version 2 only", management.ssh_version == 2,
            "ip ssh version 2, after crypto key generate rsa modulus 1024 or more",
        ))
    expected = f"{req.device} has " + ", ".join(setting[0] for setting in settings)
    missing = [setting for setting in settings if not setting[1]]
    if not missing:
        return CheckOutcome(passed=True, expected=expected, actual=expected)
    actual = "missing: " + ", ".join(setting[0] for setting in missing)
    detail = f"Configure on {req.device}: " + "; ".join(setting[2] for setting in missing)
    if len(missing) == len(settings):
        return CheckOutcome.fail(expected, actual, detail=detail)
    return CheckOutcome.partial(expected, actual, fraction=0.5, detail=detail)


__all__ = [
    "CheckOutcome",
    "Validator",
    "check_access_policy",
    "check_access_vlan",
    "check_connectivity",
    "check_dhcp_client",
    "check_nat_published",
    "check_nat_source",
    "check_ospf_neighbor",
    "check_ospf_area",
    "check_ospf_passive",
    "check_ospf_route",
    "check_etherchannel",
    "check_port_security",
    "check_remote_access",
    "check_device_hardening",
    "check_host_gateway",
    "check_host_ip",
    "check_interface_mode",
    "check_ip_address",
    "check_static_route",
    "check_stp_edge",
    "check_stp_root",
    "check_subinterface_encapsulation",
    "check_trunk_allowed_vlans",
    "check_trunk_native_vlan",
    "check_vlan_exists",
    "check_vlan_name",
]
