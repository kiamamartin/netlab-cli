"""ccna-hsrp-001: one gateway address shared by two routers."""

from __future__ import annotations

from tests.unit.test_hsrp import LAB, R1, R2, VIP

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state


def _after(r1: list[str], r2: list[str]) -> Assessment:
    state = build_initial_state(LAB)
    for device, lines in (("R1", r1), ("R2", r2)):
        session = CliSession(state, device)
        for line in ["enable", "conf t", *lines]:
            assert session.execute(line) == "", line
    return grade(LAB, state)


def _lost(assessment: Assessment) -> dict[str, int]:
    """Points earned by each requirement that is not met in full."""
    return {
        r.requirement_id: r.points_earned for r in assessment.results
        if r.points_earned < r.points_possible
    }


def test_untouched_scores_nothing() -> None:
    assert _after([], []).earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(R1, R2).percentage == 100


def test_without_priority_r2_wins_on_its_address() -> None:
    r1 = [line for line in R1 if "priority" not in line]
    assert _lost(_after(r1, R2)) == {"r1-active": 0, "r2-standby": 10}


def test_without_preempt() -> None:
    r1 = [line for line in R1 if "preempt" not in line]
    r2 = [line for line in R2 if "preempt" not in line]
    assert _lost(_after(r1, r2)) == {"r1-active": 12, "r2-standby": 10}


def test_one_router_is_no_redundancy() -> None:
    assert _lost(_after(R1, [])) == {"r2-standby": 0, "failover": 0}


def test_another_group_number_answers_twice() -> None:
    r2 = ["int g0/0/0", f"standby 20 ip {VIP}", "standby 20 preempt"]
    # Pulling R1's cable leaves one gateway, so the failover check passes.
    assert _lost(_after(R1, r2)) == {"r2-standby": 0, "pc-a-srv1": 0}
