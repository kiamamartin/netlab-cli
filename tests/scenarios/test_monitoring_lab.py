"""ccna-mon-001: NTP, syslog and SNMP toward one server."""

from __future__ import annotations

from tests.unit.test_monitoring import LAB, R1, SW1

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state


def _after(**devices: list[str]) -> Assessment:
    state = build_initial_state(LAB)
    for device, lines in devices.items():
        session = CliSession(state, device)
        for line in ["enable", "conf t", *lines]:
            assert session.execute(line) == "", line
    return grade(LAB, state)


def _lost(assessment: Assessment) -> dict[str, int]:
    return {
        r.requirement_id: r.points_earned for r in assessment.results
        if r.points_earned < r.points_possible
    }


def test_untouched_scores_nothing() -> None:
    assert _after().earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(R1=R1, SW1=SW1).percentage == 100


def test_the_switch_without_a_gateway_logs_into_the_void() -> None:
    assessment = _after(R1=R1, SW1=SW1[:-1])
    assert _lost(assessment) == {"sw1-syslog": 10}
    syslog = next(r for r in assessment.results if r.requirement_id == "sw1-syslog")
    assert syslog.detail == "logs to 10.0.20.100 do not arrive: SW1 has no default gateway"


def test_the_switch_waits_for_the_router() -> None:
    assert _lost(_after(R1=R1[1:], SW1=SW1)) == {"r1-ntp": 0, "sw1-ntp": 10}


def test_the_wrong_level() -> None:
    r1 = [*R1, "logging trap informational"]
    assert _lost(_after(R1=r1, SW1=SW1)) == {"r1-syslog": 7}


def test_a_community_without_its_list() -> None:
    r1 = [*R1[:3], "snmp-server community NETVIEW RO", "no snmp-server community public"]
    assert _lost(_after(R1=r1, SW1=SW1)) == {"r1-snmp": 15}


def test_public_left_behind() -> None:
    assert _lost(_after(R1=R1[:-1], SW1=SW1)) == {"r1-snmp": 15}


def test_read_write_instead_of_read_only() -> None:
    r1 = [*R1[:4], "snmp-server community NETVIEW RW 10", "no snmp-server community public"]
    assert _lost(_after(R1=r1, SW1=SW1)) == {"r1-snmp": 15}
