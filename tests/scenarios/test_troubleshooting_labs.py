"""Troubleshooting labs: broken as promised, fair to solve, no free points."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.unit.test_scenario_loader import minimal_scenario_dict
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.core.errors import ScenarioError
from netlab.grading import Assessment, grade, render_assessment
from netlab.ios.machine import CliSession
from netlab.network.state import NetworkState
from netlab.scenarios import (
    build_initial_state,
    discover_scenarios,
    load_scenario_file,
    parse_scenario,
)
from netlab.scenarios.schema import Scenario

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
LABS = {
    scenario.id: scenario
    for _path, scenario in discover_scenarios(SCENARIOS_DIR)[0]
    if scenario.difficulty.value == "troubleshooting"
}
ONE, THREE, ROUTES = "ccna-tshoot-001", "ccna-tshoot-002", "ccna-tshoot-003"

Repair = tuple[str, list[str]]
TRUNK: Repair = ("SW1", ["interface gi0/1", "switchport trunk allowed vlan add 20"])
GATEWAY: Repair = ("PC-A", ["ip default-gateway 192.168.10.1"])
TAG: Repair = ("R1", ["interface gi0/0/0.20", "encapsulation dot1q 20"])
PORT: Repair = ("SW1", ["interface gi0/4", "no shutdown"])
NEXT_HOP: Repair = ("R1", ["no ip route 192.168.30.0 255.255.255.0",
                           "ip route 192.168.30.0 255.255.255.0 10.0.12.2"])
NETWORK: Repair = ("R1", ["no ip route 192.168.2.0 255.255.255.0",
                          "ip route 192.168.20.0 255.255.255.0 10.0.12.2"])
WAY_BACK: Repair = ("R3", ["ip route 192.168.20.0 255.255.255.0 10.0.23.1"])
REPAIRS = {
    ONE: [TRUNK],
    THREE: [GATEWAY, TAG, PORT],
    ROUTES: [NEXT_HOP, NETWORK, WAY_BACK],
}


def _after(lab: Scenario, *repairs: Repair) -> tuple[NetworkState, Assessment]:
    state = build_initial_state(lab)
    for hostname, commands in repairs:
        session = CliSession(state, hostname)
        enter = ("enable",) if hostname.startswith(("PC", "SRV")) else ("enable", "conf t")
        for command in (*enter, *commands):
            assert session.execute(command) == "", command
    return state, grade(lab, state)


def test_every_lab_here_is_covered() -> None:
    assert set(LABS) == set(REPAIRS)


@pytest.mark.parametrize("lab_id", REPAIRS)
class TestEveryLab:
    def test_untouched_scores_only_for_keeping_the_design(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id])
        assert assessment.earned_points == 15
        assert {r.category for r in assessment.passed_checks} == {"Design Kept"}

    def test_repaired_scores_in_full(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id], *REPAIRS[lab_id])
        assert assessment.percentage == 100

    def test_default_report_tells_the_symptom_not_the_cause(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id])
        failed = render_assessment(assessment).split("FAILED")[1].split("By category")[0]
        assert "no reply" in failed
        assert not re.search(r"Gi|VLAN|allowed|shut|gateway|tagged|route|next hop", failed)

    def test_hints_give_every_lost_point_a_cause(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id])
        assert all(result.detail for result in assessment.failed_checks)


def test_one_fault_is_named_by_its_hint() -> None:
    _state, assessment = _after(LABS[ONE])
    hints = {r.detail for r in assessment.failed_checks}
    assert hints == {"VLAN 20 is not allowed on SW1 Gi0/1"}


def test_three_faults_have_three_different_hints() -> None:
    _state, assessment = _after(LABS[THREE])
    hints = {r.requirement_id: r.detail for r in assessment.failed_checks}
    assert hints["pc-a-reaches-srv1"] == (
        "no device has the address 192.168.10.254, the default gateway of PC-A"
    )
    assert hints["pc-b-reaches-srv1"] == (
        "R1 Gi0/0/0.20 expects traffic tagged with VLAN 200, "
        "but it arrives tagged with VLAN 20"
    )
    assert hints["pc-c-reaches-srv1"] == "SW1 Gi0/4 is shut down"


@pytest.mark.parametrize(
    ("repair", "solved"),
    [(GATEWAY, "pc-a-reaches-srv1"), (TAG, "pc-b-reaches-srv1"), (PORT, "pc-c-reaches-srv1")],
)
def test_each_repair_earns_its_points_alone(repair: Repair, solved: str) -> None:
    _state, assessment = _after(LABS[THREE], repair)
    assert assessment.earned_points == 40
    assert solved in {r.requirement_id for r in assessment.passed_checks}


def test_routing_faults_have_three_different_hints() -> None:
    _state, assessment = _after(LABS[ROUTES])
    assert {r.requirement_id: r.detail for r in assessment.failed_checks} == {
        "pc-a-reaches-srv1": "the route on R1 to 192.168.30.0/24 is not used: "
        "R1 cannot reach its next hop, 10.0.23.2",
        "pc-b-reaches-srv1": "SRV1 cannot reply: R3 has no interface on the network of "
        "192.168.20.10, and no route to it",
        "pc-a-reaches-pc-b": "R1 has no interface on the network of 192.168.20.10, "
        "and no route to it",
    }


@pytest.mark.parametrize(
    ("repair", "solved", "points"),
    [(NEXT_HOP, "pc-a-reaches-srv1", 45), (WAY_BACK, "pc-b-reaches-srv1", 45),
     (NETWORK, "pc-a-reaches-pc-b", 40)],
)
def test_each_routing_repair_earns_its_points_alone(
    repair: Repair, solved: str, points: int
) -> None:
    _state, assessment = _after(LABS[ROUTES], repair)
    assert assessment.earned_points == points
    assert solved in {r.requirement_id for r in assessment.passed_checks}


def test_default_routes_are_a_fair_repair() -> None:
    """The tickets ask for a working network, not for particular routes."""
    _state, assessment = _after(
        LABS[ROUTES],
        ("R1", ["no ip route 192.168.30.0 255.255.255.0", "ip route 0.0.0.0 0.0.0.0 10.0.12.2"]),
        ("R3", ["ip route 0.0.0.0 0.0.0.0 10.0.23.1"]),
    )
    assert assessment.percentage == 100


@pytest.mark.parametrize(
    ("lab_id", "repairs"),
    [
        # Moving PC-B into PC-A's VLAN, with or without a matching address.
        (ONE, [("SW1", ["interface gi0/3", "switchport access vlan 10"]),
               ("PC-B", ["ip address 192.168.10.20 255.255.255.0",
                         "ip default-gateway 192.168.10.1"])]),
        # Moving VLAN 20 to the wrong tag instead of correcting the tag.
        (THREE, [GATEWAY, PORT,
                 ("SW1", ["vlan 200", "interface gi0/1",
                          "switchport trunk allowed vlan add 200",
                          "interface gi0/3", "switchport access vlan 200"])]),
        # Moving PC-B's office to the mistyped network.
        (ROUTES, [NEXT_HOP,
                  ("R2", ["interface gi0/0/2", "ip address 192.168.2.1 255.255.255.0"]),
                  ("PC-B", ["ip address 192.168.2.10 255.255.255.0",
                            "ip default-gateway 192.168.2.1"]),
                  ("R3", ["ip route 192.168.2.0 255.255.255.0 10.0.23.1"])]),
    ],
)
def test_working_around_the_design_is_not_full_marks(
    lab_id: str, repairs: list[Repair]
) -> None:
    _state, assessment = _after(LABS[lab_id], *repairs)
    assert 85 <= assessment.earned_points < 100
    assert "Design Kept" in {r.category for r in assessment.failed_checks}


@pytest.mark.parametrize(
    ("lab_id", "device", "command", "evidence"),
    [
        (ONE, "SW1", "show interfaces trunk", r"Gi0/1 +10\n"),
        (THREE, "PC-A", "show running-config", "ip default-gateway 192.168.10.254"),
        (THREE, "R1", "show running-config", "encapsulation dot1[qQ] 200"),
        (THREE, "SW1", "show running-config", r"interface GigabitEthernet0/4[^!]*\n shutdown"),
        (ROUTES, "R1", "show running-config", "ip route 192.168.30.0 255.255.255.0 10.0.23.2"),
        (ROUTES, "R1", "show ip route", r"S +192\.168\.2\.0/24"),
        (ROUTES, "R1", "show ip route", r"(?s)\A(?!.*192\.168\.30\.0)"),
        (ROUTES, "R3", "show ip route", r"(?s)\A(?!.*192\.168\.20\.0)"),
    ],
)
def test_faults_can_be_found_with_show_commands(
    lab_id: str, device: str, command: str, evidence: str
) -> None:
    session = CliSession(build_initial_state(LABS[lab_id]), device)
    session.execute("enable")
    assert re.search(evidence, session.execute(command))


class TestInitialSubinterfaces:
    @staticmethod
    def _lab(**interface: object) -> dict:
        data = minimal_scenario_dict()
        data["topology"]["devices"].append(
            {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]}
        )
        data["initial_state"] = {"interfaces": [{"device": "R1", **interface}]}
        return data

    def test_created_with_its_tag_and_address(self) -> None:
        data = self._lab(interface="Gi0/0.10", encapsulation=10,
                         ip={"address": "10.0.0.1", "prefix": 24})
        interface = build_initial_state(parse_scenario(data)).get_interface("R1", "Gi0/0.10")
        assert interface.parent == "GigabitEthernet0/0"
        assert interface.encapsulation_vlan == 10
        assert interface.cidr == "10.0.0.1/24"

    @pytest.mark.parametrize(
        ("interface", "problem"),
        [
            ({"interface": "Gi0/9.10", "encapsulation": 10}, "GigabitEthernet0/9"),
            ({"interface": "Gi0/0", "encapsulation": 10}, "only valid on subinterfaces"),
            ({"device": "SW1", "interface": "Gi0/1.10", "encapsulation": 10}, "not a router"),
            ({"interface": "Gi0/0.10", "encapsulation": 5000}, "encapsulation"),
        ],
    )
    def test_mistakes_are_refused(self, interface: dict, problem: str) -> None:
        with pytest.raises(ScenarioError, match=problem):
            build_initial_state(parse_scenario(self._lab(**interface)))


class TestInitialRoutes:
    @staticmethod
    def _lab(**route: object) -> dict:
        data = minimal_scenario_dict()
        data["topology"]["devices"].append(
            {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]}
        )
        data["initial_state"] = {"routes": [
            {"device": "R1", "network": "10.1.0.0/16", "next_hop": "10.0.0.2", **route}
        ]}
        return data

    def test_configured_like_the_command(self) -> None:
        state = build_initial_state(parse_scenario(self._lab(distance=5)))
        session = CliSession(state, "R1")
        session.execute("enable")
        assert "ip route 10.1.0.0 255.255.0.0 10.0.0.2 5" in session.execute("sh run")

    @pytest.mark.parametrize(
        ("route", "problem"),
        [
            ({"device": "SW1"}, "SW1 is not a router"),
            ({"device": "R9"}, "R9"),
            ({"network": "10.1.0.5/16"}, "network"),
            ({"distance": 0}, "distance"),
        ],
    )
    def test_mistakes_are_refused(self, route: dict, problem: str) -> None:
        with pytest.raises(ScenarioError, match=problem):
            build_initial_state(parse_scenario(self._lab(**route)))


def test_list_filters_by_every_level() -> None:
    result = CliRunner().invoke(
        app, ["list", "--difficulty", "Troubleshooting", "--scenarios-dir", str(SCENARIOS_DIR)]
    )
    assert result.exit_code == 0, result.output
    assert ONE in result.output
    assert "ccna-vlan-001" not in result.output


def test_files_load() -> None:
    for number in ("001", "002", "003"):
        path = SCENARIOS_DIR / "troubleshooting" / f"ccna-tshoot-{number}.yaml"
        assert load_scenario_file(path).difficulty.value == "troubleshooting"
