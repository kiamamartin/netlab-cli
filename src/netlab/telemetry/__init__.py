"""Submit history: every graded attempt, kept on this computer only.

One SQLite file next to the saved sessions (decision B12). Unlike a session it
is only ever added to, so starting a lab over does not erase what was learned.
Nothing here grades: it stores what the engine returned.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from netlab.core.errors import DomainError
from netlab.grading.models import Assessment
from netlab.persistence import sessions_dir
from netlab.scenarios.schema import Difficulty, InterfaceModeRequirement, Requirement, Scenario

SCHEMA_VERSION = 1
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS submits (
        id INTEGER PRIMARY KEY,
        scenario_id TEXT NOT NULL,
        scenario_version INTEGER NOT NULL,
        submitted_at TEXT NOT NULL,
        earned INTEGER NOT NULL,
        possible INTEGER NOT NULL,
        hints INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS checks (
        submit_id INTEGER NOT NULL REFERENCES submits (id),
        requirement_id TEXT NOT NULL,
        topic TEXT NOT NULL,
        earned INTEGER NOT NULL,
        possible INTEGER NOT NULL
    )""",
)

_TOPICS = {
    "vlan_exists": "VLANs",
    "vlan_name": "VLANs",
    "access_vlan": "Access ports",
    "trunk_native_vlan": "Trunks",
    "trunk_allowed_vlans": "Trunks",
    "ip_address": "IP addressing",
    "host_ip": "IP addressing",
    "host_gateway": "Default gateways",
    "subinterface_encapsulation": "Router subinterfaces",
    "static_route": "Static routes",
    "connectivity": "Connectivity",
    "access_policy": "Access lists",
    "dhcp_client": "DHCP",
    "ospf_neighbor": "OSPF",
    "ospf_route": "OSPF",
    "ospf_passive": "OSPF",
    "stp_root": "Spanning tree",
    "stp_edge": "Spanning tree",
    "etherchannel": "EtherChannel",
    "port_security": "Port security",
    "nat_source": "NAT",
    "nat_published": "NAT",
    "remote_access": "Device access",
    "device_hardening": "Device access",
    "ipv6_address": "IPv6",
    "ipv6_route": "IPv6",
    "ipv6_autoconfig": "IPv6",
    "hsrp": "Gateway redundancy",
    "dhcp_snooping": "DHCP snooping",
    "arp_inspection": "ARP inspection",
    "discovery": "CDP and LLDP",
    "ntp": "NTP",
    "ospf_area": "OSPF areas",
    "syslog": "Syslog",
    "snmp": "SNMP",
}


class HistoryError(DomainError):
    """The submit history could not be read or written."""


@dataclass(frozen=True)
class CheckRecord:
    """The points one check earned in one submit."""

    topic: str
    earned: int
    possible: int


@dataclass(frozen=True)
class Submit:
    """One graded attempt at a lab."""

    scenario_id: str
    submitted_at: datetime
    earned: int
    possible: int
    hints: bool
    checks: tuple[CheckRecord, ...]

    @property
    def percentage(self) -> int:
        return round(self.earned * 100 / self.possible)

    @property
    def missed_topics(self) -> list[str]:
        """Topics that lost points, in the lab's order."""
        return list(dict.fromkeys(c.topic for c in self.checks if c.earned < c.possible))


@dataclass(frozen=True)
class TopicProgress:
    """How a topic stands across labs."""

    topic: str
    percentage: int  # over the latest submit of each lab
    missed: int  # submits that lost points on it
    submits: int  # submits that tested it


def topic_of(scenario: Scenario, requirement: Requirement) -> str:
    """What a check is about, named the same in every lab.

    Troubleshooting labs count as one topic: their other checks pass before the
    student does anything, which says nothing about VLANs or addressing.
    """
    if scenario.difficulty is Difficulty.TROUBLESHOOTING:
        return "Troubleshooting"
    if isinstance(requirement, InterfaceModeRequirement):
        return "Trunks" if requirement.mode == "trunk" else "Access ports"
    return _TOPICS[requirement.type]


def history_path() -> Path:
    return sessions_dir() / "history.sqlite3"  # not *.json, so never taken for a session


@contextlib.contextmanager
def _database(path: Path) -> Iterator[sqlite3.Connection]:
    """The open database; a submit and its checks are stored together or not at all."""
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=2)) as database, database:
            version = database.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise HistoryError(f"{path} was written by a newer version of NetLab")
            yield database
    except sqlite3.Error as exc:
        raise HistoryError(f"could not use the submit history {path}: {exc}") from exc


def record_submit(scenario: Scenario, assessment: Assessment, *, hints: bool = False) -> None:
    """Add one graded attempt; raises :class:`HistoryError` if it cannot."""
    topics = {r.id: topic_of(scenario, r) for r in scenario.requirements}
    path = history_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HistoryError(f"could not use the submit history {path}: {exc}") from exc
    with _database(path) as database:
        for statement in _SCHEMA:
            database.execute(statement)
        database.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        submit_id = database.execute(
            "INSERT INTO submits (scenario_id, scenario_version, submitted_at, earned, "
            "possible, hints) VALUES (?, ?, ?, ?, ?, ?)",
            (
                scenario.id,
                scenario.version,
                datetime.now(UTC).isoformat(),
                assessment.earned_points,
                assessment.total_points,
                hints,
            ),
        ).lastrowid
        database.executemany(
            "INSERT INTO checks VALUES (?, ?, ?, ?, ?)",
            [
                (submit_id, r.requirement_id, topics[r.requirement_id],
                 r.points_earned, r.points_possible)
                for r in assessment.results
            ],
        )


def load_submits(scenario_id: str | None = None) -> list[Submit]:
    """Every submit, oldest first; of one lab when ``scenario_id`` is given."""
    path = history_path()
    if not path.is_file():
        return []
    with _database(path) as database:
        if database.execute("PRAGMA user_version").fetchone()[0] == 0:
            return []  # the first submit never finished
        checks: dict[int, list[CheckRecord]] = {}
        for submit_id, *values in database.execute(
            "SELECT submit_id, topic, earned, possible FROM checks ORDER BY rowid"
        ):
            checks.setdefault(submit_id, []).append(CheckRecord(*values))
        return [
            Submit(lab, datetime.fromisoformat(at), earned, possible, bool(hints),
                   tuple(checks.get(submit_id, ())))
            for submit_id, lab, at, earned, possible, hints in database.execute(
                "SELECT id, scenario_id, submitted_at, earned, possible, hints "
                "FROM submits ORDER BY id"
            )
            if scenario_id in (None, lab)
        ]


def topic_progress(submits: Sequence[Submit]) -> list[TopicProgress]:
    """Each topic's standing, the ones to review first."""
    latest = {submit.scenario_id: submit for submit in submits}.values()
    topics: list[TopicProgress] = []
    for topic in dict.fromkeys(c.topic for submit in submits for c in submit.checks):
        now = [c for submit in latest for c in submit.checks if c.topic == topic]
        possible = sum(c.possible for c in now)
        topics.append(
            TopicProgress(
                topic=topic,
                percentage=round(sum(c.earned for c in now) * 100 / possible) if possible else 0,
                missed=sum(topic in submit.missed_topics for submit in submits),
                submits=sum(any(c.topic == topic for c in s.checks) for s in submits),
            )
        )
    return sorted(topics, key=lambda t: (t.percentage, -t.missed / t.submits, t.topic))


__all__ = [
    "CheckRecord",
    "HistoryError",
    "Submit",
    "TopicProgress",
    "history_path",
    "load_submits",
    "record_submit",
    "topic_of",
    "topic_progress",
]
