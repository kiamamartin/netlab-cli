"""ccna-snoop-001: a rogue DHCP server, kept out by DHCP snooping."""

from __future__ import annotations

from tests.unit.test_dhcp_snooping import LAB, SW1, SW2

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state


def _after(sw1: list[str], sw2: list[str], renew: bool = True) -> Assessment:
    state = build_initial_state(LAB)
    for device, lines in (("SW1", sw1), ("SW2", sw2)):
        session = CliSession(state, device)
        for line in ["enable", "conf t", *lines]:
            assert session.execute(line) == "", line
    if renew:
        CliSession(state, "PC-A").execute("ip address dhcp")
    return grade(LAB, state)


def _lost(assessment: Assessment) -> dict[str, int]:
    return {
        r.requirement_id: r.points_earned for r in assessment.results
        if r.points_earned < r.points_possible
    }


def test_untouched_scores_nothing() -> None:
    assert _after([], [], renew=False).earned_points == 0


def test_a_renewal_alone_brings_the_rogue_back() -> None:
    assert _after([], []).earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(SW1, SW2).percentage == 100


def test_without_renewing_the_old_lease_stays() -> None:
    lost = _after(SW1, SW2, renew=False)
    assert _lost(lost) == {"pc-a-lease": 0, "pc-a-srv1": 0}
    lease = next(r for r in lost.results if r.requirement_id == "pc-a-lease")
    assert lease.detail == "R1 answers now; run ip address dhcp on PC-A"


def test_an_untrusted_uplink_leaves_everyone_without_an_address() -> None:
    assert _lost(_after(SW1, SW2[:2])) == {"sw2-snooping": 12, "pc-a-lease": 0, "pc-a-srv1": 0}


def test_trusting_every_port_lets_the_rogue_in() -> None:
    sw2 = [*SW2, "int range g0/2 - 3", "ip dhcp snooping trust"]
    assert _lost(_after(SW1, sw2)) == {"sw2-snooping": 12, "pc-a-lease": 0, "pc-a-srv1": 0}


def test_snooping_on_sw2_alone_is_enough_for_the_lease() -> None:
    assert _lost(_after([], SW2)) == {"sw1-snooping": 0}
