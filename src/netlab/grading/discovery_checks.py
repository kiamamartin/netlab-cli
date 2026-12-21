"""Check for the ``discovery`` requirement: CDP or LLDP neighbors, seen or kept out."""

from __future__ import annotations

from netlab.grading.checks import CheckOutcome, _device
from netlab.network.discovery import NAMES, neighbors, why_not_seen
from netlab.network.state import NetworkState
from netlab.scenarios.schema import DiscoveryRequirement


def check_discovery(state: NetworkState, requirement: object) -> CheckOutcome:
    """Every neighbor in ``sees`` is listed, and no device in ``hidden_from`` lists this one."""
    req: DiscoveryRequirement = requirement  # type: ignore[assignment]
    name = NAMES[req.protocol]
    device = _device(state, req.device)
    parts = []
    if req.sees:
        parts.append(f"{req.device} lists {', '.join(req.sees)} by {name}")
    if req.hidden_from:
        parts.append(f"{', '.join(req.hidden_from)} cannot see {req.device}")
    expected = "; ".join(parts)
    listed = {entry.device.node_id for entry in neighbors(state, device, req.protocol)}
    problems = [
        f"{req.device} does not list {other}: {why_not_seen(state, device, other, req.protocol)}"
        for other in req.sees
        if other not in listed
    ]
    for other in req.hidden_from:
        ports = [
            state.get_interface(req.device, entry.remote_port).short_name
            for entry in neighbors(state, state.device(other), req.protocol)
            if entry.device.node_id == req.device
        ]
        if ports:
            fix = "no cdp enable" if req.protocol == "cdp" else "no lldp transmit"
            problems.append(
                f"{other} sees {req.device} on {req.device} {', '.join(ports)} ({fix} there)"
            )
    actual = (
        f"{req.device} lists " + (", ".join(sorted(listed)) or "no one")
        + (f"; problems: {len(problems)}" if problems else "")
    )
    if not problems:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    return CheckOutcome.fail(expected, actual, detail="; ".join(problems))


__all__ = ["check_discovery"]
