"""Checks for IPv6 requirements: addresses, static routes and SLAAC."""

from __future__ import annotations

from netlab.core.errors import UnknownInterfaceError
from netlab.devices.host import Host
from netlab.devices.ipv6 import ios_text
from netlab.devices.router import Router
from netlab.grading.checks import CheckOutcome, _device
from netlab.network import ipv6
from netlab.network.state import NetworkState
from netlab.scenarios.schema import (
    Ipv6AddressRequirement,
    Ipv6AutoconfigRequirement,
    Ipv6RouteRequirement,
)


def check_ipv6_address(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when only one of two addresses is right, or the interface is down."""
    req: Ipv6AddressRequirement = requirement  # type: ignore[assignment]
    device = _device(state, req.device)
    wanted = [ios_text(a) for a in (req.address, req.link_local) if a is not None]
    expected = f"{req.device} {req.interface} has {' and '.join(wanted)}"
    try:
        interface = device.get_interface(req.interface)
    except UnknownInterfaceError:
        return CheckOutcome.fail(expected, "interface does not exist")
    present = [ios_text(a) for a in ipv6.global_addresses(state, device, interface)]
    local = ipv6.link_local(device, interface)
    if local is not None:
        present.append(f"{ios_text(local)} (link-local)")
    actual = ", ".join(present) or "IPv6 is off"
    missing = []
    if req.address is not None and req.address not in ipv6.global_addresses(
        state, device, interface
    ):
        missing.append(f"ipv6 address {ios_text(req.address)}")
    if req.link_local is not None and local != req.link_local:
        missing.append(f"ipv6 address {ios_text(req.link_local)} link-local")
    up = state.interface_is_up(device.node_id, interface.name)
    if not missing:
        if up:
            return CheckOutcome(passed=True, expected=expected, actual=actual)
        return CheckOutcome.partial(
            expected, f"{actual}, but the interface is down", fraction=0.5,
            detail=f"{req.device} {interface.short_name} is down",
        )
    detail = f"Configure on {req.device} {interface.short_name}: " + "; ".join(missing)
    if len(missing) < len(wanted):
        return CheckOutcome.partial(expected, actual, fraction=0.5, detail=detail)
    return CheckOutcome.fail(expected, actual, detail=detail)


def check_ipv6_route(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when the route is configured but cannot be used."""
    req: Ipv6RouteRequirement = requirement  # type: ignore[assignment]
    router = _device(state, req.device)
    via = " ".join(
        str(part) for part in (req.interface, req.next_hop and ios_text(req.next_hop)) if part
    )
    expected = f"route to {ios_text(req.network)}" + (f" via {via}" if via else "")
    if not isinstance(router, Router):
        return CheckOutcome.fail(expected, f"{req.device} is not a router")
    command = f"ipv6 route {ios_text(req.network)} {via or '<next-hop>'}"
    same_network = [r for r in router.ipv6_routes if r.network == req.network]
    matching = [
        r for r in same_network
        if req.next_hop in (None, r.next_hop) and req.interface in (None, r.interface)
    ]
    if not matching:
        if same_network:
            found = ", ".join(_describe(r) for r in same_network)
            return CheckOutcome.fail(
                expected, f"configured via {found}", detail=f"Configure instead: {command}"
            )
        return CheckOutcome.fail(expected, "no such route", detail=f"Configure: {command}")
    in_use = {
        (r.network, r.interface, r.next_hop)
        for r in ipv6.routing_table(state, router) if r.code == "S"
    }
    if any((r.network, r.interface, r.next_hop) in in_use for r in matching):
        return CheckOutcome(passed=True, expected=expected, actual=expected)
    route = matching[0]
    if route.interface is not None:
        why = f"{req.device} {route.interface} must be up and have IPv6 on"
    else:
        why = f"{req.device} has no connected network that contains the next hop"
    return CheckOutcome.partial(
        f"{expected} in the routing table", "configured but not in use", fraction=0.5,
        detail=why,
    )


def _describe(route: object) -> str:
    parts = [getattr(route, "interface", None), getattr(route, "next_hop", None)]
    return " ".join(ios_text(p) if not isinstance(p, str) else p for p in parts if p)


def check_ipv6_autoconfig(state: NetworkState, requirement: object) -> CheckOutcome:
    """The host learned an address in the network by SLAAC, from a router's advertisement."""
    req: Ipv6AutoconfigRequirement = requirement  # type: ignore[assignment]
    host = _device(state, req.device)
    expected = f"{req.device} has an address in {ios_text(req.network)} by SLAAC"
    interface = next(iter(host.interfaces.values()), None)
    if not isinstance(host, Host) or interface is None:
        return CheckOutcome.fail(expected, f"{req.device} is not a host")
    if not interface.ipv6_autoconfig:
        return CheckOutcome.fail(
            expected, "SLAAC is off", detail=f"Type on {req.device}: ipv6 address autoconfig"
        )
    learned = [
        a for a in ipv6.global_addresses(state, host, interface) if a.network == req.network
    ]
    if learned:
        return CheckOutcome(passed=True, expected=expected, actual=ios_text(learned[0]))
    prefixes = ipv6.slaac_prefixes(state, host, interface)
    if prefixes:
        found = ", ".join(ios_text(p) for p in prefixes)
        return CheckOutcome.fail(
            expected, f"routers advertise {found}",
            detail=f"The router on the link of {req.device} needs an address in "
            f"{ios_text(req.network)}",
        )
    if ipv6.advertisers(state, host, interface):
        detail = f"The router on the link of {req.device} has no /64 address to advertise"
    else:
        detail = (
            f"No router on the link of {req.device} sends router advertisements: "
            "it needs ipv6 unicast-routing and IPv6 on that interface"
        )
    return CheckOutcome.fail(expected, "no address learned", detail=detail)


def why_no_ipv6_reply(state: NetworkState, source: str, destination: str) -> str | None:
    """For ``connectivity`` with ``ipv6``: why a ping to the destination fails."""
    target = ipv6.first_global(state, state.device(destination))
    if target is None:
        return f"{destination} has no global IPv6 address"
    return ipv6.why_unreachable(state, source, target)


__all__ = [
    "check_ipv6_address",
    "check_ipv6_autoconfig",
    "check_ipv6_route",
    "why_no_ipv6_reply",
]
