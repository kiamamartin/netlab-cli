"""Check for the ``hsrp`` requirement: a standby group and the router's role in it."""

from __future__ import annotations

from netlab.core.errors import UnknownInterfaceError
from netlab.devices.router import Router
from netlab.grading.checks import CheckOutcome, _device
from netlab.network import hsrp
from netlab.network.state import NetworkState
from netlab.scenarios.schema import HsrpRequirement


def check_hsrp(state: NetworkState, requirement: object) -> CheckOutcome:
    """Half when the settings are right but the role is not, or the other way round."""
    req: HsrpRequirement = requirement  # type: ignore[assignment]
    router = _device(state, req.device)
    expected = f"{req.device} {req.interface}: standby {req.group} ip {req.virtual_ip}"
    if req.priority is not None:
        expected += f", priority {req.priority}"
    if req.preempt:
        expected += ", preempt"
    if req.state is not None:
        expected += f", {req.state}"
    if not isinstance(router, Router):
        return CheckOutcome.fail(expected, f"{req.device} is not a router")
    try:
        interface = router.get_interface(req.interface)
    except UnknownInterfaceError:
        return CheckOutcome.fail(expected, "interface does not exist")
    where = f"{req.device} {interface.short_name}"
    settings = interface.standby.get(req.group)
    if settings is None:
        others = ", ".join(str(g) for g in sorted(interface.standby)) or "none"
        return CheckOutcome.fail(
            expected, f"no standby group {req.group} (groups: {others})",
            detail=f"Configure on {where}: standby {req.group} ip {req.virtual_ip}",
        )
    fixes = []
    if settings.ip != req.virtual_ip:
        fixes.append(f"standby {req.group} ip {req.virtual_ip}")
    if req.priority is not None and settings.priority != req.priority:
        fixes.append(f"standby {req.group} priority {req.priority}")
    if req.preempt is not None and settings.preempt != req.preempt:
        fixes.append(f"{'' if req.preempt else 'no '}standby {req.group} preempt")
    role = hsrp.role(state, router, interface, req.group)
    actual = (
        f"standby {req.group} ip {settings.ip or 'not set'}, priority {settings.priority}"
        f"{', preempt' if settings.preempt else ''}, {role.lower()}"
    )
    role_ok = req.state is None or role.lower() == req.state
    if not fixes and role_ok:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    if not role_ok:
        why = _why_role(state, router, interface, req.group, role)
        if fixes:
            return CheckOutcome.fail(
                expected, actual, detail=f"Configure on {where}: {'; '.join(fixes)}. {why}"
            )
        return CheckOutcome.partial(expected, actual, fraction=0.5, detail=why)
    return CheckOutcome.partial(
        expected, actual, fraction=0.5, detail=f"Configure on {where}: {'; '.join(fixes)}"
    )


def _why_role(state: NetworkState, router: Router, interface: object, group: int,
              role: str) -> str:
    """Who holds the role instead, and why, from the election."""
    from netlab.devices.interface import Interface

    assert isinstance(interface, Interface)
    if role == "Init":
        if not state.interface_is_up(router.node_id, interface.name):
            return f"{router.node_id} {interface.short_name} is down"
        return f"{router.node_id} {interface.short_name} has no address, so HSRP cannot start"
    ranked = hsrp.members(state, router, interface, group)
    names = ", ".join(
        f"{m.router.node_id} (priority {m.priority}, {m.interface.ip_address})" for m in ranked
    )
    return (
        f"The highest priority becomes active, then the highest address. In group {group}: "
        f"{names or 'nobody else'}"
    )


__all__ = ["check_hsrp"]
