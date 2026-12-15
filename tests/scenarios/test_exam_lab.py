"""ccna-exam-001: everything at once, graded on results."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(Path(__file__).parents[2] / "scenarios" / "exam" / "ccna-exam-001.yaml")
Part = tuple[str, list[str]]


def _subinterface(vlan: int) -> list[str]:
    return [f"int gi0/0/0.{vlan}", f"encapsulation dot1q {vlan}",
            f"ip address 10.1.{vlan}.1 255.255.255.0"]


def _pool(name: str, net: int) -> list[str]:
    return [f"ip dhcp excluded-address 10.1.{net}.1 10.1.{net}.10", f"ip dhcp pool {name}",
            f"network 10.1.{net}.0 255.255.255.0", f"default-router 10.1.{net}.1",
            "dns-server 10.1.30.10"]


SWITCH: Part = ("SW1", [
    "vlan 10", "name STAFF", "vlan 20", "name GUESTS", "vlan 30", "name SERVERS",
    "int gi0/2", "switchport mode access", "switchport access vlan 10",
    "int gi0/3", "switchport mode access", "switchport access vlan 20",
    "int gi0/4", "switchport mode access", "switchport access vlan 30",
    "int gi0/1", "switchport mode trunk", "switchport trunk allowed vlan 10,20,30"])
ADDRESSES: Part = ("R1", [
    *_subinterface(10), *_subinterface(20), *_subinterface(30),
    "int gi0/0/1", "ip address 10.1.255.1 255.255.255.252",
    "int gi0/0/2", "ip address 203.0.113.1 255.255.255.0"])
BRANCH: Part = ("R2", ["int gi0/0/0", "ip address 10.1.255.2 255.255.255.252",
                       "int gi0/0/1", "ip address 10.1.40.1 255.255.255.0"])
SERVER: Part = ("SRV1", ["ip address 10.1.30.10 255.255.255.0", "ip default-gateway 10.1.30.1"])
ROUTE_OUT: Part = ("R2", ["ip route 0.0.0.0 0.0.0.0 10.1.255.1"])
ROUTE_BACK: Part = ("R1", ["ip route 10.1.40.0 255.255.255.0 10.1.255.2"])
POOLS: Part = ("R1", [*_pool("STAFF", 10), *_pool("GUESTS", 20), *_pool("BRANCH", 40)])
RELAY: Part = ("R2", ["int gi0/0/1", "ip helper-address 10.1.255.1"])
RULES = [
    "ip access-list extended GUESTS", "permit udp any any eq bootps",
    "permit tcp any host 10.1.30.10 eq www", "permit udp any host 10.1.30.10 eq domain",
    "deny ip any 10.1.0.0 0.0.255.255", "permit ip 10.1.20.0 0.0.0.255 any",
]
APPLY = ["int gi0/0/0.20", "ip access-group GUESTS in"]
GUESTS: Part = ("R1", [*RULES, *APPLY])
RENEW: list[Part] = [(pc, ["ip address dhcp"]) for pc in ("PC-A", "PC-B", "PC-C")]
COMPLETE = [SWITCH, ADDRESSES, BRANCH, SERVER, ROUTE_OUT, ROUTE_BACK, POOLS, RELAY, GUESTS]


def _after(*parts: Part) -> Assessment:
    state = build_initial_state(LAB)
    for device, commands in parts:
        session = CliSession(state, device)
        host = device.startswith(("PC", "SRV"))
        for command in ([] if host else ["enable", "conf t"]) + commands:
            output = session.execute(command)
            assert command == "ip address dhcp" or output == "", command
    return grade(LAB, state)


def _lost(assessment: Assessment) -> set[str]:
    return {r.requirement_id for r in assessment.results if r.points_earned < r.points_possible}


def test_untouched_scores_nothing() -> None:
    assert _after().earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(*COMPLETE, *RENEW).percentage == 100


def test_points_grow_with_each_stage() -> None:
    done: list[Part] = []
    for parts, points in (
        ([SWITCH], 20),
        ([ADDRESSES, BRANCH, SERVER], 49),
        ([ROUTE_OUT, ROUTE_BACK, POOLS, RELAY], 85),
        ([GUESTS], 100),
    ):
        done += parts
        assert _after(*done, *RENEW).earned_points == points


@pytest.mark.parametrize(
    ("missing", "lost"),
    [
        (ROUTE_BACK, {"pc-c-lease", "staff-reaches-branch", "branch-reaches-inet",
                      "guests-not-in-branch"}),
        (RELAY, {"pc-c-lease", "staff-reaches-branch", "branch-reaches-inet",
                 "guests-not-in-branch"}),
        (GUESTS, {"guests-on-srv1", "guests-not-in-staff", "guests-not-in-branch"}),
        (ROUTE_OUT, {"staff-reaches-branch", "branch-reaches-inet"}),
    ],
)
def test_one_part_missing(missing: Part, lost: set[str]) -> None:
    parts = [part for part in COMPLETE if part is not missing]
    assert _lost(_after(*parts, *RENEW)) == lost


@pytest.mark.parametrize(
    ("forgotten", "lost"),
    [
        ("permit udp any any eq bootps", {"pc-b-lease", "guests-on-srv1", "guests-not-in-staff",
                                          "guests-not-in-branch", "guests-reach-inet"}),
        ("permit udp any host 10.1.30.10 eq domain", {"guests-on-srv1"}),
        ("permit ip 10.1.20.0 0.0.0.255 any", {"guests-reach-inet"}),
    ],
)
def test_one_access_list_line_missing(forgotten: str, lost: set[str]) -> None:
    rules = [line for line in RULES if line != forgotten]
    parts = [part for part in COMPLETE if part is not GUESTS]
    assert _lost(_after(*parts, ("R1", [*rules, *APPLY]), *RENEW)) == lost


def test_other_fair_solutions_score_in_full() -> None:
    """Separate routes on R2, and one outbound list per protected network."""
    parts = [part for part in COMPLETE if part not in (ROUTE_OUT, GUESTS)]
    guests = "10.1.20.0 0.0.0.255"
    other: list[Part] = [
        ("R2", ["ip route 10.1.0.0 255.255.0.0 10.1.255.1",
                "ip route 203.0.113.0 255.255.255.0 10.1.255.1"]),
        ("R1", [f"access-list 101 permit tcp {guests} host 10.1.30.10 eq 80",
                f"access-list 101 permit udp {guests} host 10.1.30.10 eq 53",
                f"access-list 101 deny ip {guests} any", "access-list 101 permit ip any any",
                "access-list 10 deny 10.1.20.0 0.0.0.255", "access-list 10 permit any",
                "int gi0/0/0.30", "ip access-group 101 out",
                "int gi0/0/0.10", "ip access-group 10 out",
                "int gi0/0/1", "ip access-group 10 out"]),
    ]
    assert _after(*parts, *other, *RENEW).percentage == 100
