"""ccna-route-001: every step earns its points, and only the whole lab earns 100."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_scenario_loader import minimal_scenario_dict

from netlab.core.errors import ScenarioError
from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file, parse_scenario
from netlab.scenarios.loader import validate_requirements

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "routing" / "ccna-route-001.yaml"
)
LINK = {
    "R1": ["interface gi0/0/0", "ip address 10.0.0.1 255.255.255.252", "no shutdown"],
    "R2": ["interface gi0/0/0", "ip address 10.0.0.2 255.255.255.252", "no shutdown"],
}
TO_B = "ip route 192.168.20.0 255.255.255.0 10.0.0.2"
TO_A = "ip route 192.168.10.0 255.255.255.0 10.0.0.1"


def _grade(r1: list[str], r2: list[str]) -> Assessment:
    state = build_initial_state(LAB)
    for router, commands in (("R1", r1), ("R2", r2)):
        session = CliSession(state, router)
        for command in ("enable", "conf t", *commands):
            assert session.execute(command) == "", command
    return grade(LAB, state)


@pytest.mark.parametrize(
    ("r1", "r2", "points"),
    [
        ([], [], 0),
        (LINK["R1"], LINK["R2"], 20),
        ([*LINK["R1"], TO_B], LINK["R2"], 40),  # no way back
        ([*LINK["R1"], TO_B], [*LINK["R2"], TO_A], 100),
        ([TO_B], [TO_A], 20),  # routes configured, but the link is down: half
        # The wrong next hop, then both: the wrong one still takes traffic.
        ([*LINK["R1"], TO_B.replace("0.2", "0.3")], [*LINK["R2"], TO_A], 40),
        # Default routes connect the offices but are not what was asked for.
        ([*LINK["R1"], "ip route 0.0.0.0 0.0.0.0 10.0.0.2"],
         [*LINK["R2"], "ip route 0.0.0.0 0.0.0.0 10.0.0.1"], 60),
    ],
)
def test_points(r1: list[str], r2: list[str], points: int) -> None:
    assert _grade(r1, r2).earned_points == points


def test_hint_gives_the_command() -> None:
    results = {r.requirement_id: r for r in _grade(LINK["R1"], LINK["R2"]).failed_checks}
    assert results["r1-route"].detail == f"Configure: {TO_B}"


def _with_route_check(**fields: str) -> dict:
    data = minimal_scenario_dict()
    data["requirements"] = [
        {"id": "r", "category": "c", "points": 100, "type": "static_route", **fields}
    ]
    return data


def test_authors_cannot_ask_a_switch_for_routes() -> None:
    data = _with_route_check(device="SW1", network="10.0.0.0/24", next_hop="10.1.0.1")
    with pytest.raises(ScenarioError, match="needs a router"):
        scenario = parse_scenario(data)
        raise ScenarioError("; ".join(validate_requirements(scenario)))


def test_authors_cannot_ask_for_a_network_with_host_bits() -> None:
    data = _with_route_check(device="R1", network="10.0.0.5/24", next_hop="10.1.0.1")
    with pytest.raises(ScenarioError, match="not a valid IPv4 network"):
        parse_scenario(data)
