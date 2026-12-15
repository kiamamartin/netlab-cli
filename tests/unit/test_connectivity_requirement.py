"""The ``connectivity`` requirement: graded by the same walk as ``ping``."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from netlab.core.errors import ScenarioError
from netlab.grading import grade, render_assessment
from netlab.ios.machine import CliSession
from netlab.network.reachability import can_ping, why_unreachable
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, load_scenario_file
from netlab.scenarios.schema import Scenario
from tests.scenarios.test_golden_ccna_vlan_001 import golden_configuration

SOURCE = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"


def _lab(tmp_path: Path, **fields: object) -> Scenario:
    """The first lab, graded only on whether PC-A reaches PC-B."""
    data = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    data["requirements"] = [{
        "id": "reach", "category": "Connectivity", "points": 100,
        "description": "PC-A must reach PC-B",
        "type": "connectivity", "source": "PC-A", "destination": "PC-B", **fields,
    }]
    path = tmp_path / "lab.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_scenario_file(path)


@pytest.fixture()
def state() -> NetworkState:
    state = build_initial_state(load_scenario_file(SOURCE))
    golden_configuration(state)
    return state


def _configure(state: NetworkState, hostname: str, *commands: str) -> None:
    session = CliSession(state, hostname)
    enter = ("enable",) if hostname.startswith("PC") else ("enable", "conf t")
    for command in (*enter, *commands):
        assert session.execute(command) == "", command


REASONS = [
    ("SW1", ["interface gi0/1", "shutdown"], "SW1 Gi0/1 is shut down"),
    ("SW1", ["interface gi0/3", "shutdown"], "SW1 Gi0/3 is shut down"),
    ("SW1", ["interface gi0/1", "switchport mode access"],
     "SW1 Gi0/1 is an access port in VLAN 1, but the traffic is in VLAN 10"),
    ("SW1", ["interface gi0/3", "switchport access vlan 10"],
     "SW1 Gi0/3 is an access port in VLAN 10, but the traffic is in VLAN 20"),
    ("SW1", ["interface gi0/1", "switchport trunk allowed vlan 10"],
     "VLAN 20 is not allowed on SW1 Gi0/1"),
    ("SW1", ["interface gi0/1", "switchport trunk native vlan 10"],
     "R1 Gi0/0/0.10 expects traffic tagged with VLAN 10, but it arrives untagged"),
    ("SW1", ["interface gi0/2", "switchport access vlan 20"],
     "R1 Gi0/0/0.10 expects traffic tagged with VLAN 10, but it arrives tagged with VLAN 20"),
    ("SW1", ["no vlan 20"], "VLAN 20 does not exist on SW1"),
    ("R1", ["interface gi0/0/0", "shutdown"], "R1 Gi0/0/0 is shut down"),
    ("R1", ["interface gi0/0/0.20", "shutdown"], "R1 Gi0/0/0.20 is shut down"),
    ("R1", ["interface gi0/0/0.20", "no ip address"],
     "R1 has no interface on the network of 192.168.20.10, and no route to it"),
    ("R1", ["interface gi0/0/0.10", "ip address 192.168.10.2 255.255.255.0"],
     "no device has the address 192.168.10.1, the default gateway of PC-A"),
    ("PC-A", ["ip default-gateway 172.16.0.1"],
     "the default gateway of PC-A, 172.16.0.1, is not on its own network"),
    ("PC-B", ["ip default-gateway 192.168.20.254"],
     "PC-B cannot reply: no device has the address 192.168.20.254, "
     "the default gateway of PC-B"),
    ("PC-B", ["ip address 192.168.20.10 255.255.0.0"],
     "PC-B cannot reply: PC-B (192.168.20.10/16) and PC-A (192.168.10.10/24) "
     "do not share a network; check their addresses and masks"),
    ("PC-B", ["ip address 192.168.10.10 255.255.255.0"],
     "PC-A and PC-B both have the address 192.168.10.10"),
]


@pytest.mark.parametrize(("device", "commands", "reason"), REASONS)
def test_names_what_is_in_the_way(
    state: NetworkState, device: str, commands: list[str], reason: str
) -> None:
    assert why_unreachable(state, "PC-A", "PC-B") is None
    _configure(state, device, *commands)
    assert why_unreachable(state, "PC-A", "PC-B") == reason


def test_missing_settings(state: NetworkState) -> None:
    state.device("PC-B").default_gateway = None  # type: ignore[attr-defined]
    assert why_unreachable(state, "PC-A", "PC-B") == (
        "PC-B cannot reply: PC-B has no default gateway"
    )
    fresh = build_initial_state(load_scenario_file(SOURCE))
    assert why_unreachable(fresh, "PC-A", "PC-B") == "PC-B has no IP address"
    _configure(fresh, "PC-B", "ip address 192.168.20.10 255.255.255.0")
    assert why_unreachable(fresh, "PC-A", "PC-B") == "PC-A has no IP address"


def test_address_on_a_switch_port(state: NetworkState) -> None:
    _configure(state, "SW1", "interface gi0/2", "ip address 192.168.10.5 255.255.255.0")
    reason = (
        "the address on SW1 Gi0/2 is not in any VLAN; "
        "a switch needs it on a VLAN interface"
    )
    assert not can_ping(state, "PC-A", "192.168.10.5")
    assert not can_ping(state, "SW1", "192.168.10.10")
    assert why_unreachable(state, "PC-A", "SW1") == reason
    assert why_unreachable(state, "SW1", "PC-A") == reason


def test_borrowing_the_source_address_does_not_count(state: NetworkState) -> None:
    """A device always answers itself; that is not reaching the other one."""
    _configure(state, "PC-B", "ip address 192.168.10.10 255.255.255.0")
    assert can_ping(state, "PC-A", "192.168.10.10")
    assert why_unreachable(state, "PC-A", "PC-B") is not None


class TestGrading:
    def test_blank_lab_scores_nothing(self, tmp_path: Path) -> None:
        lab = _lab(tmp_path)
        assert grade(lab, build_initial_state(lab)).earned_points == 0

    def test_working_network_scores_in_full(
        self, tmp_path: Path, state: NetworkState
    ) -> None:
        assert grade(_lab(tmp_path), state).earned_points == 100

    def test_reason_is_only_given_as_a_hint(
        self, tmp_path: Path, state: NetworkState
    ) -> None:
        _configure(state, "SW1", "interface gi0/1", "switchport trunk allowed vlan 10")
        before = state.model_dump(mode="json")
        assessment = grade(_lab(tmp_path), state)
        assert state.model_dump(mode="json") == before
        shown = "    expected: PC-A can reach PC-B\n    found:    no reply\n"
        plain = render_assessment(assessment)
        assert shown in plain
        assert "Gi0/1" not in plain
        assert (
            shown + "    hint:     VLAN 20 is not allowed on SW1 Gi0/1\n"
        ) in render_assessment(assessment, hints=True)


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"source": "PC-Z"}, "reach: unknown device 'PC-Z'"),
        ({"destination": "PC-Z"}, "reach: unknown device 'PC-Z'"),
        ({"destination": "R1"},
         "reach: connectivity needs a pc or server as destination, but R1 is a router"),
        ({"destination": "PC-A"}, "reach: source and destination are both PC-A"),
    ],
)
def test_broken_references_are_refused(
    tmp_path: Path, fields: dict[str, str], problem: str
) -> None:
    with pytest.raises(ScenarioError) as caught:
        _lab(tmp_path, **fields)
    assert problem in str(caught.value)
