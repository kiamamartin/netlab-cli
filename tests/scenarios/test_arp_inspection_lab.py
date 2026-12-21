"""ccna-dai-001: a host claims the gateway's address; dynamic ARP inspection stops it."""

from __future__ import annotations

from tests.unit.test_arp_inspection import INSPECT, LAB, SW1, SW2, TRUST

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state


def _after(sw1: list[str], sw2: list[str]) -> Assessment:
    state = build_initial_state(LAB)
    for device, lines in (("SW1", sw1), ("SW2", sw2)):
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
    assert _after([], []).earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(SW1, SW2).percentage == 100


def test_inspecting_with_nothing_trusted_cuts_everyone_off() -> None:
    assert _lost(_after([INSPECT], [INSPECT])) == {"sw1-dai": 12, "sw2-dai": 12, "pc-a-srv1": 0}


def test_forgetting_the_trunk_on_sw1() -> None:
    assert _lost(_after([INSPECT, "int g0/1", TRUST], SW2)) == {"sw1-dai": 12, "pc-a-srv1": 0}


def test_trusting_the_hackers_port_lets_it_in() -> None:
    sw2 = [*SW2, "int g0/3", TRUST]
    assert _lost(_after(SW1, sw2)) == {"sw2-dai": 12, "pc-a-srv1": 0}


def test_sw2_alone_is_enough_to_connect() -> None:
    assert _lost(_after([], SW2)) == {"sw1-dai": 0}
