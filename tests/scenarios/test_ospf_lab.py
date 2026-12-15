"""ccna-ospf-001: points for neighbours, learned routes and the chosen path."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_scenario_loader import minimal_scenario_dict

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file, parse_scenario
from netlab.scenarios.loader import validate_requirements

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "routing" / "ccna-ospf-001.yaml"
)
ROUTERS = ("R1", "R2", "R3")
Part = tuple[str, list[str]]
OSPF: list[Part] = [
    (r, ["router ospf 1", "network 10.0.0.0 0.0.255.255 area 0",
         "network 192.168.0.0 0.0.255.255 area 0"]) for r in ROUTERS
]
PASSIVE: list[Part] = [(r, ["router ospf 1", "passive-interface gi0/0/2"]) for r in ROUTERS]
COST: list[Part] = [(r, ["int gi0/0/1", "ip ospf cost 10"]) for r in ("R1", "R3")]
STATIC: list[Part] = [
    ("R1", ["ip route 192.168.20.0 255.255.255.0 10.0.12.2",
            "ip route 192.168.30.0 255.255.255.0 10.0.12.2"]),
    ("R2", ["ip route 192.168.10.0 255.255.255.0 10.0.12.1",
            "ip route 192.168.30.0 255.255.255.0 10.0.23.2"]),
    ("R3", ["ip route 192.168.10.0 255.255.255.0 10.0.23.1",
            "ip route 192.168.20.0 255.255.255.0 10.0.23.1"]),
]


def _grade(*parts: Part) -> Assessment:
    state = build_initial_state(LAB)
    for router, commands in parts:
        session = CliSession(state, router)
        for command in ("enable", "conf t", *commands):
            assert session.execute(command) == "", command
    return grade(LAB, state)


@pytest.mark.parametrize(
    ("parts", "points"),
    [
        ([], 0),
        (OSPF, 75),  # the direct line is used: half for both paths
        ([*OSPF, *PASSIVE], 90),
        ([*OSPF, *PASSIVE, *COST], 100),
        ([*OSPF, *PASSIVE, COST[0]], 95),  # only one direction
        (STATIC, 25),  # connected, but not what was asked for
        ([*OSPF, *PASSIVE, *COST, *STATIC], 70),
        # The backup line is off: traffic is right, the backup is gone.
        ([*OSPF, *PASSIVE, ("R1", ["int gi0/0/1", "shutdown"])], 90),
    ],
)
def test_points(parts: list[Part], points: int) -> None:
    assert _grade(*parts).earned_points == points


def test_every_lost_point_has_a_hint() -> None:
    for parts in ([], OSPF, STATIC, [*OSPF, *STATIC]):
        assert all(r.detail for r in _grade(*parts).failed_checks)


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"type": "ospf_neighbor", "neighbor": "R1"}, "must be another router"),
        ({"type": "ospf_neighbor", "neighbor": "SW1"}, "must be another router"),
        ({"type": "ospf_neighbor", "neighbor": "R9"}, "must be another router"),
        ({"type": "ospf_route", "device": "SW1", "network": "10.0.0.0/24"}, "needs a router"),
        ({"type": "ospf_passive", "interface": "Gi0/9"}, "has no interface"),
    ],
)
def test_author_mistakes(fields: dict, problem: str) -> None:
    data = minimal_scenario_dict()
    data["topology"]["devices"].append(
        {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]}
    )
    data["requirements"] = [
        {"id": "r", "category": "c", "points": 100, "device": "R1", **fields}
    ]
    assert problem in "; ".join(validate_requirements(parse_scenario(data)))
