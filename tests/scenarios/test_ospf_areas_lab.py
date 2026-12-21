"""ccna-ospf-002: two area border routers join areas 1 and 2 to the backbone."""

from __future__ import annotations

from tests.unit.test_ospf_areas import LAB, R2, R3, R4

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
    assert _after(R2=R2, R3=R3, R4=R4).percentage == 100


def test_r4_left_in_the_wrong_area() -> None:
    assessment = _after(R2=R2, R3=R3)
    assert _lost(assessment) == {
        "r4-area": 0, "r1-inter-area": 0, "r4-inter-area": 0, "pc-a-srv1": 0,
    }
    connectivity = next(r for r in assessment.results if r.requirement_id == "pc-a-srv1")
    assert "R3 Gi0/0/1 is in area 2, but R4 Gi0/0/0 is in area 0" in (connectivity.detail or "")


def test_matching_r4_instead_makes_it_the_border() -> None:
    r3 = ["router ospf 1", "network 10.0.23.0 0.0.0.3 area 0", "network 10.2.34.0 0.0.0.3 area 0"]
    assert _lost(_after(R2=R2, R3=r3)) == {"r3-areas": 7, "r4-area": 0}


def test_one_big_area_works_but_is_not_the_design() -> None:
    everything = ["router ospf 1", "network 0.0.0.0 255.255.255.255 area 0"]
    r1 = ["router ospf 1", "network 192.168.1.0 0.0.0.255 area 0",
          "network 10.1.12.0 0.0.0.3 area 0"]  # entered again, they move
    r4 = ["router ospf 1", "network 10.2.34.0 0.0.0.3 area 0",
          "network 172.16.2.0 0.0.0.255 area 0"]
    assert _lost(_after(R1=r1, R2=everything, R3=everything, R4=r4)) == {
        "r2-areas": 7, "r3-areas": 7, "r4-area": 0, "r1-inter-area": 7, "r4-inter-area": 7,
    }


def test_without_area_0_nothing_crosses() -> None:
    r2 = ["router ospf 1", "network 10.0.0.0 0.255.255.255 area 1"]
    r3 = ["router ospf 1", "network 10.0.23.0 0.0.0.3 area 1", "network 10.2.34.0 0.0.0.3 area 2"]
    assert _lost(_after(R2=r2, R3=r3, R4=R4)) == {
        "r2-areas": 7, "r3-areas": 7, "r1-inter-area": 0, "r4-inter-area": 0, "pc-a-srv1": 0,
    }
