"""ccna-exam-002: EtherChannel, spanning tree, port security, OSPF and NAT at once."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(Path(__file__).parents[2] / "scenarios" / "exam" / "ccna-exam-002.yaml")
Part = tuple[str, list[str]]

EDGE = ["spanning-tree portfast", "spanning-tree bpduguard enable"]
STICKY = ["switchport port-security", "switchport port-security mac-address sticky"]
BUNDLE = ["int range gi0/1 - 2", "channel-group 1 mode active",
          "int po1", "switchport mode trunk", "switchport trunk allowed vlan 10,30"]

SW1_BUNDLE: Part = ("SW1", BUNDLE)
SW2_BUNDLE: Part = ("SW2", BUNDLE)
ROOT: Part = ("SW1", ["spanning-tree vlan 10 root primary", "spanning-tree vlan 30 root primary"])
EDGES: list[Part] = [("SW2", ["int gi0/3", *EDGE]),
                     ("SW1", ["int gi0/4", *EDGE])]
STICKY_PORTS: Part = ("SW2", ["int gi0/3", *STICKY])
R1_OSPF: Part = ("R1", [
    "ip route 0.0.0.0 0.0.0.0 203.0.113.1", "router ospf 1",
    "network 10.2.255.0 0.0.0.3 area 0", "network 10.2.10.0 0.0.0.255 area 0",
    "network 10.2.30.0 0.0.0.255 area 0", "passive-interface gi0/0/0.10",
    "passive-interface gi0/0/0.30", "default-information originate"])
R2_OSPF: Part = ("R2", [
    "router ospf 1", "network 10.2.255.0 0.0.0.3 area 0",
    "network 10.2.40.0 0.0.0.255 area 0", "passive-interface gi0/0/1"])
NAT: Part = ("R1", [
    "int gi0/0/0.10", "ip nat inside", "int gi0/0/0.30", "ip nat inside",
    "int gi0/0/1", "ip nat inside", "int gi0/0/2", "ip nat outside",
    "ip access-list standard INSIDE", "permit 10.2.0.0 0.0.255.255",
    "ip nat inside source list INSIDE interface gi0/0/2 overload",
    "ip nat inside source static 10.2.30.10 203.0.113.5"])


def _srv1_port(state: NetworkState) -> Part:
    server = state.device("SRV1")
    address = server.mac_address(next(iter(server.interfaces)))
    return ("SW1", ["int gi0/4", "switchport port-security",
                    f"switchport port-security mac-address {address}"])


SWITCHING = [SW1_BUNDLE, SW2_BUNDLE, ROOT, *EDGES]
ROUTING = [R1_OSPF, R2_OSPF, NAT]
COMPLETE = [*SWITCHING, STICKY_PORTS, *ROUTING]


def _after(*parts: Part, srv1: bool = True) -> Assessment:
    state = build_initial_state(LAB)
    for device, commands in [*parts, *([_srv1_port(state)] if srv1 else [])]:
        session = CliSession(state, device)
        for command in ["enable", "conf t", *commands]:
            assert session.execute(command) == "", command
    return grade(LAB, state)


def _lost(assessment: Assessment) -> set[str]:
    return {r.requirement_id for r in assessment.results if r.points_earned < r.points_possible}


def test_untouched_scores_nothing() -> None:
    assert _after(srv1=False).earned_points == 0


def test_complete_scores_in_full() -> None:
    assert _after(*COMPLETE).percentage == 100


def test_points_grow_with_each_stage() -> None:
    # Port security on SRV1's port is typed in with the first stage.
    done: list[Part] = []
    for parts, points in (
        (SWITCHING, 48),
        ([STICKY_PORTS], 54),
        ([R1_OSPF, R2_OSPF], 82),
        ([NAT], 100),
    ):
        done += parts
        assert _after(*done).earned_points == points


@pytest.mark.parametrize(
    ("missing", "lost"),
    [
        # Without the bundle at one end, staff are cut off; SW1 is still set up right.
        (SW2_BUNDLE, {"sw1-bundle", "sw2-bundle", "sw2-po1-vlans",
                      "staff-survives", "pc-a-address", "staff-reaches-branch"}),
        (ROOT, {"sw1-root-vlan10", "sw1-root-vlan30"}),
        (R2_OSPF, {"r1-r2", "r1-to-branch", "r2-to-staff", "r2-to-servers", "r2-default",
                   "r2-branch-passive", "pc-c-address", "branch-reaches-srv1",
                   "staff-reaches-branch"}),
        (NAT, {"pc-a-address", "pc-c-address", "srv1-published"}),
    ],
)
def test_one_part_missing(missing: Part, lost: set[str]) -> None:
    parts = [part for part in COMPLETE if part is not missing]
    assert _lost(_after(*parts)) == lost


def test_default_route_not_passed_on() -> None:
    r1 = ("R1", [c for c in R1_OSPF[1] if c != "default-information originate"])
    parts = [r1 if part is R1_OSPF else part for part in COMPLETE]
    assert _lost(_after(*parts)) == {"r2-default", "pc-c-address"}


def test_other_fair_solutions_score_in_full() -> None:
    """A priority instead of root primary, wide network lines and a numbered list."""
    parts = [part for part in COMPLETE if part not in (ROOT, R1_OSPF, R2_OSPF, NAT)]
    other: list[Part] = [
        ("SW1", ["spanning-tree vlan 10 priority 4096", "spanning-tree vlan 30 priority 4096"]),
        ("R1", ["ip route 0.0.0.0 0.0.0.0 203.0.113.1", "router ospf 7",
                "network 10.2.0.0 0.0.255.255 area 0", "passive-interface gi0/0/0.10",
                "default-information originate",
                "int gi0/0/0.10", "ip nat inside", "int gi0/0/0.30", "ip nat inside",
                "int gi0/0/1", "ip nat inside", "int gi0/0/2", "ip nat outside",
                "access-list 1 permit 10.2.10.0 0.0.0.255",
                "access-list 1 permit 10.2.40.0 0.0.0.255",
                "ip nat inside source list 1 interface gi0/0/2 overload",
                "ip nat inside source static 10.2.30.10 203.0.113.5"]),
        ("R2", ["router ospf 2", "network 0.0.0.0 255.255.255.255 area 0",
                "passive-interface gi0/0/1"]),
    ]
    assert _after(*parts, *other).percentage == 100
