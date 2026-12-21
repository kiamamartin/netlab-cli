"""Checks for ``ntp``, ``syslog`` and ``snmp``: configured, and working across the network.

Each is half when the setting is there but does not work yet, or is only partly
right; nothing when the setting itself is missing.
"""

from __future__ import annotations

from netlab.devices.monitoring import SEVERITIES
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.grading.checks import CheckOutcome, _device
from netlab.network.monitoring import OWN_CLOCK, ntp_sync, snmp_refusal, syslog_problem
from netlab.network.state import NetworkState
from netlab.scenarios.schema import NtpRequirement, SnmpRequirement, SyslogRequirement


def _managed(state: NetworkState, name: str) -> Router | Switch | None:
    device = _device(state, name)
    return device if isinstance(device, Router | Switch) else None


def _outcome(expected: str, actual: str, problems: list[str]) -> CheckOutcome:
    if not problems:
        return CheckOutcome(passed=True, expected=expected, actual=actual)
    return CheckOutcome.partial(expected, actual, fraction=0.5, detail="; ".join(problems))


def check_ntp(state: NetworkState, requirement: object) -> CheckOutcome:
    req: NtpRequirement = requirement  # type: ignore[assignment]
    expected = f"{req.device} synchronized by NTP to {req.server}"
    device = _managed(state, req.device)
    if device is None:
        return CheckOutcome.fail(expected, f"{req.device} is not a router or switch")
    if req.server not in device.monitoring.ntp_servers:
        return CheckOutcome.fail(
            expected, "no such NTP server", detail=f"On {req.device}: ntp server {req.server}"
        )
    sync = ntp_sync(state, device)
    if isinstance(sync, str):
        return _outcome(expected, "not synchronized", [sync])
    if sync.reference != str(req.server):
        source = "its own clock (ntp master)" if sync.reference == OWN_CLOCK else sync.reference
        return _outcome(
            expected, f"synchronized to {source}",
            [f"{req.device} takes its time from {source} instead"],
        )
    return _outcome(expected, f"synchronized, stratum {sync.stratum}", [])


def check_syslog(state: NetworkState, requirement: object) -> CheckOutcome:
    req: SyslogRequirement = requirement  # type: ignore[assignment]
    expected = f"{req.device} sends logs of level {req.level} to {req.host}"
    device = _managed(state, req.device)
    if device is None:
        return CheckOutcome.fail(expected, f"{req.device} is not a router or switch")
    settings = device.monitoring
    if req.host not in settings.logging_hosts:
        return CheckOutcome.fail(
            expected, "no such syslog server", detail=f"On {req.device}: logging host {req.host}"
        )
    level = SEVERITIES[settings.logging_trap]
    problems = []
    if level != req.level:
        problems.append(f"the level is {level}: logging trap {req.level} on {req.device}")
    unreached = syslog_problem(state, device, req.host)
    if unreached is not None:
        problems.append(unreached)
    return _outcome(expected, f"level {level}, link {'down' if unreached else 'up'}", problems)


def check_snmp(state: NetworkState, requirement: object) -> CheckOutcome:
    req: SnmpRequirement = requirement  # type: ignore[assignment]
    access = "read-only" if req.access == "ro" else "read-write"
    expected = f"community {req.community} on {req.device}, {access}" + (
        f", for {', '.join(req.allowed)} only" if req.denied else ""
    )
    device = _managed(state, req.device)
    if device is None:
        return CheckOutcome.fail(expected, f"{req.device} is not a router or switch")
    community = device.monitoring.snmp_communities.get(req.community)
    if community is None:
        return CheckOutcome.fail(
            expected, "no such community",
            detail=f"On {req.device}: snmp-server community {req.community} {req.access.upper()}",
        )
    problems = []
    if community.access != req.access:
        problems.append(f"it is {community.access.upper()}, not {req.access.upper()}")
    for manager in req.allowed:
        refusal = snmp_refusal(state, manager, device, req.community)
        if refusal is not None:
            problems.append(refusal)
    for manager in req.denied:
        if snmp_refusal(state, manager, device, req.community) is None:
            problems.append(
                f"{manager} can read it too: give the community a standard access list "
                f"that permits only {', '.join(req.allowed) or 'the managers'}"
            )
    problems += [
        f"community {name} is still there: no snmp-server community {name}"
        for name in req.removed
        if name in device.monitoring.snmp_communities
    ]
    actual = f"{community.access.upper()}" + (
        f", access list {community.access_list}" if community.access_list else ""
    )
    return _outcome(expected, actual, problems)


__all__ = ["check_ntp", "check_snmp", "check_syslog"]
