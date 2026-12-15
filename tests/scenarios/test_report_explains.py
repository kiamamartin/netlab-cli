"""The report says what was found; the fix is shown only on request."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.grading import grade, render_assessment
from netlab.ios.machine import CliSession
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, discover_scenarios, load_scenario_file
from netlab.scenarios.schema import Scenario

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
LABS = [scenario for _path, scenario in discover_scenarios(SCENARIOS_DIR)[0]]
FOOTER = "Add --hints to see how to fix these."

# Everything a student could get wrong on the first lab, besides omitting it.
MISTAKES = {
    "SW1": [
        "vlan 10", "name WRONG",
        "interface gi0/1", "switchport mode trunk", "switchport trunk native vlan 99",
        "switchport trunk allowed vlan 10",
        "interface gi0/2", "switchport mode trunk", "switchport access vlan 10",
        "interface gi0/3", "switchport mode access", "switchport access vlan 30",
    ],
    "R1": [
        "interface gi0/0/0.10", "encapsulation dot1q 99",
        "ip address 192.168.10.2 255.255.255.0",
        "interface gi0/0/0.20", "ip address 172.16.0.1 255.255.0.0",
    ],
    "PC-A": ["end", "ip address 10.0.0.1 255.0.0.0", "ip default-gateway 10.0.0.9"],
}


def _first_lab() -> Scenario:
    return load_scenario_file(SCENARIOS_DIR / "vlan" / "ccna-vlan-001.yaml")


def _with_mistakes(scenario: Scenario) -> NetworkState:
    state = build_initial_state(scenario)
    for hostname, commands in MISTAKES.items():
        session = CliSession(state, hostname)
        for command in ("enable", "conf t", *commands):
            assert session.execute(command) == "", command
    return state


def _states() -> list[tuple[Scenario, NetworkState]]:
    first = _first_lab()
    return [(lab, build_initial_state(lab)) for lab in LABS] + [
        (first, _with_mistakes(first))
    ]


@pytest.mark.parametrize(("scenario", "state"), _states())
def test_every_lost_point_is_explained_and_fixable(
    scenario: Scenario, state: NetworkState
) -> None:
    for result in grade(scenario, state).results:
        if not result.is_pass:
            assert result.expected, result.requirement_id
            assert result.actual, result.requirement_id
            assert result.detail, result.requirement_id


@pytest.mark.parametrize(("scenario", "state"), _states())
def test_default_report_gives_no_commands_away(
    scenario: Scenario, state: NetworkState
) -> None:
    report = render_assessment(grade(scenario, state))
    commands = r"switchport|dot1q|ip address|ip default|no shutdown|[Cc]onfigure:|\bvlan \d"
    assert not re.search(commands, report)
    assert "hint:" not in report
    assert FOOTER in report
    assert max(len(line) for line in report.splitlines()) < 120


def test_layout() -> None:
    scenario = _first_lab()
    state = _with_mistakes(scenario)
    state.get_interface("SW1", "gi0/2").admin_enabled = False
    plain = render_assessment(grade(scenario, state))
    assert (
        "    expected: named 'ADMIN'\n"
        "    found:    named 'WRONG'\n"
    ) in plain
    hinted = render_assessment(grade(scenario, state), hints=True)
    assert (
        "    expected: named 'ADMIN'\n"
        "    found:    named 'WRONG'\n"
        "    hint:     Configure: vlan 10, then name ADMIN\n"
    ) in hinted
    assert FOOTER not in hinted
    assert plain.splitlines()[-1] == hinted.splitlines()[-1]


def test_unpruned_trunk_is_a_range_not_4094_numbers() -> None:
    lab = next(lab for lab in LABS if lab.id == "ccna-trunk-002")
    report = render_assessment(grade(lab, build_initial_state(lab)))
    assert "    expected: only VLANs 10,20 allowed\n    found:    VLANs 1-4094 allowed" in report


def test_session_commands() -> None:
    scenario = _first_lab()
    session = CliSession(build_initial_state(scenario), "SW1", scenario=scenario)
    session.execute("enable")
    assert "hint:" not in session.execute("submit")
    for command in ("submit --hints", "assess --HINTS", "conf t", "do submit --hints"):
        output = session.execute(command)
        assert command == "conf t" or "    hint:     " in output
    assert session.execute("do submit --bogus") == (
        "% Invalid input detected at '^' marker.\n          ^"
    )


def test_assess_command() -> None:
    def run(*args: str) -> str:
        result = CliRunner().invoke(app, [*args, "--scenarios-dir", str(SCENARIOS_DIR)])
        assert result.exit_code == 0, result.output
        return result.output

    run("save", "ccna-vlan-001", "--device", "SW1")
    assert "hint:" not in run("assess", "ccna-vlan-001")
    assert "    hint:     " in run("assess", "ccna-vlan-001", "--hints")


def test_perfect_score_needs_no_footer() -> None:
    from tests.scenarios.test_golden_ccna_vlan_001 import golden_configuration

    scenario = _first_lab()
    state = build_initial_state(scenario)
    golden_configuration(state)
    report = render_assessment(grade(scenario, state))
    assert "expected:" not in report
    assert FOOTER not in report
