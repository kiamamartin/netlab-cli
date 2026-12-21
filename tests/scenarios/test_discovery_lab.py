"""ccna-cdp-001: CDP back on, LLDP for the monitoring tool, both kept from the ISP."""

from __future__ import annotations

from tests.unit.test_discovery import LAB, R1, SW1, SW2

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


def _lost(assessment: Assessment) -> list[str]:
    return [
        r.requirement_id for r in assessment.results if r.points_earned < r.points_possible
    ]


def test_untouched_scores_nothing() -> None:
    assert _after().earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(R1=R1, SW1=SW1, SW2=SW2).percentage == 100


def test_turning_cdp_off_on_the_whole_router_loses_the_lan() -> None:
    r1 = ["no cdp run", *R1]
    assert _lost(_after(R1=r1, SW1=SW1, SW2=SW2)) == ["sw1-cdp", "r1-cdp"]


def test_turning_lldp_off_on_the_whole_router_loses_the_lan() -> None:
    assert _lost(_after(R1=[*R1, "exit", "no lldp run"], SW1=SW1, SW2=SW2)) == ["r1-lldp"]


def test_lldp_left_on_toward_the_isp() -> None:
    r1 = ["lldp run", "int g0/0/1", "no cdp enable"]
    assessment = _after(R1=r1, SW1=SW1, SW2=SW2)
    assert _lost(assessment) == ["r1-lldp"]
    lldp = next(r for r in assessment.results if r.requirement_id == "r1-lldp")
    assert lldp.detail == "ISP sees R1 on R1 Gi0/0/1 (no lldp transmit there)"


def test_lldp_on_one_side_only() -> None:
    assert _lost(_after(R1=R1, SW2=SW2)) == ["r1-lldp", "sw2-lldp"]
