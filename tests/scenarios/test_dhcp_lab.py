"""ccna-dhcp-001: points follow what the PCs really received."""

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
    Path(__file__).parents[2] / "scenarios" / "services" / "ccna-dhcp-001.yaml"
)


def _pool(office: int, *, dns: bool = True) -> list[str]:
    return [
        f"ip dhcp pool OFFICE{office}", f"network 192.168.{office}0.0 255.255.255.0",
        f"default-router 192.168.{office}0.1", *(["dns-server 203.0.113.53"] if dns else []),
    ]


EXCLUDE = [f"ip dhcp excluded-address 192.168.{n}0.1 192.168.{n}0.10" for n in (1, 2)]
RELAY = ["int gi0/0/1", "ip helper-address 10.0.0.1"]
PCS = ("PC-A", "PC-B", "PC-C")


def _grade(r1: list[str], r2: list[str], clients: tuple[str, ...] = PCS) -> Assessment:
    state = build_initial_state(LAB)
    for router, commands in (("R1", r1), ("R2", r2)):
        session = CliSession(state, router)
        for command in ("enable", "conf t", *commands):
            assert session.execute(command) == "", command
    for client in clients:
        CliSession(state, client).execute("ip address dhcp")
    return grade(LAB, state)


@pytest.mark.parametrize(
    ("r1", "r2", "clients", "points"),
    [
        ([], [], (), 0),
        ([*EXCLUDE, *_pool(1), *_pool(2)], RELAY, PCS, 100),
        ([*EXCLUDE, *_pool(1), *_pool(2)], RELAY, (), 0),  # nobody asked
        ([*EXCLUDE, *_pool(1), *_pool(2)], [], PCS, 50),  # no relay
        ([*_pool(1), *_pool(2)], RELAY, PCS, 60),  # no exclusions: half, but connected
        ([*EXCLUDE, *_pool(1, dns=False), *_pool(2)], RELAY, PCS, 75),
    ],
)
def test_points(r1: list[str], r2: list[str], clients: tuple[str, ...], points: int) -> None:
    assert _grade(r1, r2, clients).earned_points == points


def test_addresses_typed_by_hand_only_earn_connectivity() -> None:
    state = build_initial_state(LAB)
    for pc, office in (("PC-A", 1), ("PC-C", 2)):
        session = CliSession(state, pc)
        session.execute(f"ip address 192.168.{office}0.20 255.255.255.0")
        session.execute(f"ip default-gateway 192.168.{office}0.1")
    assessment = grade(LAB, state)
    assert assessment.earned_points == 20
    assert assessment.results[0].actual == "address configured by hand"


def test_hints() -> None:
    results = {r.requirement_id: r.detail for r in _grade([*EXCLUDE, *_pool(1)], []).results}
    assert results["pc-c-lease"] == (
        "R2 has no DHCP pool for the network of 192.168.20.1, "
        "and no ip helper-address on Gi0/0/1"
    )
    waiting = {r.requirement_id: r.detail for r in _grade([*EXCLUDE, *_pool(1)], [], ()).results}
    assert waiting["pc-a-lease"] == "an address is available; run ip address dhcp on PC-A"
    wrong = _grade(_pool(1, dns=False), []).results[0]
    assert wrong.actual == "address 192.168.10.2, DNS server not set"
    assert "dns-server 203.0.113.53" in wrong.detail


@pytest.mark.parametrize(
    ("fields", "problem"),
    [({"device": "SW1"}, "needs a pc or server"), ({"last_address": "10.0.0.1"}, "below")],
)
def test_author_mistakes(fields: dict, problem: str) -> None:
    data = minimal_scenario_dict()
    data["requirements"] = [{
        "id": "r", "category": "c", "points": 100, "type": "dhcp_client", "device": "SW1",
        "first_address": "10.0.0.5", "last_address": "10.0.0.9", "gateway": "10.0.0.1",
        **fields,
    }]
    with pytest.raises(ScenarioError, match=problem):
        scenario = parse_scenario(data)
        raise ScenarioError("; ".join(validate_requirements(scenario)))
