"""ccna-ipv6-001: IPv6 addresses, link-local gateways, static routes and SLAAC."""

from __future__ import annotations

import pytest
from tests.unit.test_ipv6 import LAB, R1, R2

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


def _lost(assessment: Assessment) -> dict[str, str]:
    return {
        r.requirement_id: r.detail for r in assessment.results
        if r.points_earned < r.points_possible
    }


def test_untouched_scores_nothing() -> None:
    assert _after([], []).earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(R1, R2).percentage == 100


def test_without_routing_on_r2() -> None:
    lost = _lost(_after(R1, [*R2, "no ipv6 unicast-routing"]))
    assert set(lost) == {"pc-b-slaac", "pc-a-srv1", "pc-a-pc-b"}
    assert "ipv6 unicast-routing" in lost["pc-b-slaac"]
    assert lost["pc-a-srv1"] == "R2 does not pass IPv6 packets on: ipv6 unicast-routing is off"


def test_routing_on_r1_only_matters_for_passing_on() -> None:
    assert set(_lost(_after(R1[1:], R2))) == {"pc-a-srv1", "pc-a-pc-b"}


@pytest.mark.parametrize(
    ("r2_change", "lost"),
    [
        # Its own link-local address as the next hop: nobody else on the link has it.
        ("ipv6 route 2001:db8:acad:10::/64 g0/0/1 fe80::2",
         {"r2-to-lan-a", "pc-a-srv1", "pc-a-pc-b"}),
        # A global next hop works, but is not the route asked for.
        ("ipv6 route 2001:db8:acad:10::/64 2001:db8:acad:12::1", {"r2-to-lan-a"}),
    ],
)
def test_r2_route_mistakes(r2_change: str, lost: set[str]) -> None:
    r2 = [*R2[:-1], r2_change]
    assert set(_lost(_after(R1, r2))) == lost


def test_a_missing_link_local_address_cuts_off_lan_a() -> None:
    r1 = [*R1, "int g0/0/0", "no ipv6 address fe80::1 link-local"]
    lost = _lost(_after(r1, R2))
    assert set(lost) == {"r1-lan-a", "pc-a-srv1", "pc-a-pc-b"}
    assert lost["r1-lan-a"] == "Configure on R1 Gi0/0/0: ipv6 address FE80::1 link-local"


def test_eui64_instead_of_the_address_asked_for() -> None:
    r2 = [line.replace("20::1/64", "20::/64 eui-64") for line in R2]
    lost = _after(R1, r2)
    assert set(_lost(lost)) == {"r2-lan-b"}  # half: FE80::2 is right
    assert lost.earned_points == 94
