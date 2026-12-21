"""NTP, syslog and SNMP, derived from the settings and what the network lets through.

Servers are not modelled: a PC or server answers on every port, so one with
the right address is an NTP server (a stratum 1 clock), a syslog collector or
an SNMP manager. A router or switch serves time only once it has it itself:
from its own clock with ``ntp master``, or from an NTP server it reaches.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address

from netlab.core.enums import DeviceType
from netlab.devices.base import Device
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.network.reachability import send_udp
from netlab.network.state import NetworkState

NTP_PORT, SYSLOG_PORT, SNMP_PORT = 123, 514, 161
SERVER_STRATUM = 1  # a server answers as a reference clock
OWN_CLOCK = "127.127.1.1"  # the reference IOS shows for ntp master


@dataclass(frozen=True)
class Sync:
    """Synchronized at ``stratum``, to ``reference``: an address, or its own clock."""

    stratum: int
    reference: str


def ntp_sync(
    state: NetworkState, device: Router | Switch, asking: frozenset[str] = frozenset()
) -> Sync | str:
    """How ``device`` keeps time, or why it is not synchronized."""
    settings = device.monitoring
    found: list[Sync] = []
    if settings.ntp_master is not None:
        found.append(Sync(settings.ntp_master, OWN_CLOCK))
    reasons = []
    for address in settings.ntp_servers:
        answer = send_udp(state, device.node_id, address, NTP_PORT)
        if isinstance(answer, str):
            reasons.append(f"NTP server {address} gives no answer: {answer}")
            continue
        server = answer[0]
        stratum = _stratum_of(state, server, asking | {device.node_id})
        if isinstance(stratum, str):
            reasons.append(f"NTP server {address} ({server.node_id}) {stratum}")
        elif stratum < 15:
            found.append(Sync(stratum + 1, str(address)))
    if found:
        return min(found, key=lambda sync: sync.stratum)
    if reasons:
        return reasons[0]
    return f"{device.node_id} has no NTP server (ntp server)"


def _stratum_of(state: NetworkState, server: Device, asking: frozenset[str]) -> int | str:
    if server.device_type is DeviceType.SERVER:
        return SERVER_STRATUM
    if not isinstance(server, Router | Switch):
        return "is a PC: it serves no time"
    if server.node_id in asking:
        return "takes its time from this device in turn"
    theirs = ntp_sync(state, server, asking)
    if isinstance(theirs, str):
        return f"is not synchronized itself: {theirs}"
    return theirs.stratum


def syslog_problem(
    state: NetworkState, device: Router | Switch, address: IPv4Address
) -> str | None:
    """Why logs sent to ``address`` do not reach a collector, or None when they do."""
    answer = send_udp(state, device.node_id, address, SYSLOG_PORT)
    if isinstance(answer, str):
        return f"logs to {address} do not arrive: {answer}"
    if answer[0].device_type is not DeviceType.SERVER:
        return f"{address} is {answer[0].node_id}, which collects no logs"
    return None


def snmp_refusal(
    state: NetworkState, manager: str, device: Router | Switch, community: str
) -> str | None:
    """Why ``manager`` cannot read ``device`` with ``community``, or None when it can."""
    settings = device.monitoring.snmp_communities.get(community)
    if settings is None:
        return f"{device.node_id} has no SNMP community {community}"
    reasons = []
    for name in device.interface_names:
        address = device.get_interface(name).ip_address
        if address is None:
            continue
        answer = send_udp(state, manager, address, SNMP_PORT)
        if isinstance(answer, str):
            reasons.append(f"{manager} cannot reach {device.node_id} at {address}: {answer}")
            continue
        if answer[0] is not device:
            continue
        access_list = device.access_lists.get(settings.access_list or "")
        if access_list is None or not access_list.filters:
            return None  # as on IOS, a missing list lets everyone in
        entry = access_list.deciding_entry(answer[1])
        if entry is not None and entry.action == "permit":
            return None
        return (
            f"access list {settings.access_list} on community {community} refuses "
            f"{answer[1].source}"
        )
    return reasons[0] if reasons else f"{device.node_id} has no IP address"


__all__ = [
    "NTP_PORT",
    "OWN_CLOCK",
    "SNMP_PORT",
    "SYSLOG_PORT",
    "Sync",
    "ntp_sync",
    "snmp_refusal",
    "syslog_problem",
]
