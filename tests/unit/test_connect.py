"""``connect`` moves one session between the devices of a lab."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.core.enums import ConfigMode
from netlab.ios.machine import CliSession
from netlab.persistence import load_session
from netlab.scenarios import build_initial_state, load_scenario_file

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
LAB = "ccna-vlan-001"


@pytest.fixture()
def session() -> CliSession:
    scenario = load_scenario_file(SCENARIOS_DIR / "vlan" / f"{LAB}.yaml")
    return CliSession(build_initial_state(scenario), "SW1", scenario=scenario)


def _cli(*args: str, input: str):
    return CliRunner().invoke(
        app, [*args, "--scenarios-dir", str(SCENARIOS_DIR)], input=input
    )


def _run(session: CliSession, *commands: str) -> list[str]:
    return [session.execute(command) for command in commands]


def test_moves_to_the_device_and_its_commands(session: CliSession) -> None:
    assert session.execute("connect PC-A") == "Connected to PC-A."
    assert session.prompt() == "PC-A>"
    assert session.execute("ip default-gateway 192.168.10.1") == ""
    session.execute("connect SW1")
    assert session.execute("ip default-gateway 192.168.10.1").startswith("% Invalid input")


def test_each_device_keeps_its_place(session: CliSession) -> None:
    """Like moving a console cable: the other device stays as it was left."""
    _run(session, "enable", "conf t", "interface gi0/2", "connect R1")
    assert session.mode is ConfigMode.USER_EXEC
    assert session.context is None
    session.execute("enable")
    session.execute("connect SW1")
    assert session.prompt() == "SW1(config-if)#"
    session.execute("description back again")
    assert session.device.get_interface("gi0/2").description == "back again"
    session.execute("connect R1")
    assert session.prompt() == "R1#"


@pytest.mark.parametrize("text", ["connect r1", "conn R1", "CONNECT R1"])
def test_abbreviation_and_case(session: CliSession, text: str) -> None:
    session.execute(text)
    assert session.device.node_id == "R1"


def test_renamed_device_is_reached_by_its_lab_name(session: CliSession) -> None:
    _run(session, "enable", "conf t", "hostname CORE", "connect R1")
    assert "SW1" in session.execute("connect CORE")
    assert session.device.node_id == "R1"
    session.execute("connect SW1")
    assert session.prompt() == "CORE(config)#"


def test_unknown_device_changes_nothing_and_lists_devices(session: CliSession) -> None:
    _run(session, "enable", "conf t")
    output = session.execute("connect R9")
    assert output == "% unknown device 'R9' (devices: R1, SW1, PC-A, PC-B)"
    assert session.prompt() == "SW1(config)#"


def test_without_a_device_lists_them(session: CliSession) -> None:
    _run(session, "enable", "conf t", "hostname CORE")
    lines = session.execute("connect").splitlines()
    assert [line.split()[0] for line in lines[:4]] == ["R1", "SW1", "PC-A", "PC-B"]
    assert "switch" in lines[1]
    assert "CORE" in lines[1]
    assert "connected" in lines[1]
    assert "connected" not in lines[0]
    assert lines[-1] == "Switch with: connect <device>"
    assert session.device.node_id == "SW1"


def test_configure_terminal_abbreviations_unaffected(session: CliSession) -> None:
    _run(session, "enable", "conf t")
    assert session.mode is ConfigMode.GLOBAL_CONFIG


def test_whole_lab_in_one_session() -> None:
    result = _cli(
        "start", LAB, "--device", "SW1",
        input="\n".join([
            "enable", "conf t", "vlan 10", "name ADMIN", "exit", "vlan 20", "exit",
            "interface gi0/1", "switchport mode trunk",
            "switchport trunk allowed vlan 10,20", "exit",
            "interface gi0/2", "switchport mode access", "switchport access vlan 10",
            "exit",
            "interface gi0/3", "switchport mode access", "switchport access vlan 20",
            "connect R1", "enable", "conf t",
            "interface gi0/0/0.10", "encapsulation dot1q 10",
            "ip address 192.168.10.1 255.255.255.0", "exit",
            "interface gi0/0/0.20", "encapsulation dot1q 20",
            "ip address 192.168.20.1 255.255.255.0",
            "connect PC-A", "ip address 192.168.10.10 255.255.255.0",
            "ip default-gateway 192.168.10.1",
            "connect PC-B", "ip address 192.168.20.10 255.255.255.0",
            "ip default-gateway 192.168.20.1",
            "enable", "submit", "",
        ]),
    )
    assert result.exit_code == 0, result.output
    assert "Final Score: 100%" in result.output


@pytest.mark.parametrize("ending", ["exit\n", ""])
def test_resume_returns_to_the_last_device(ending: str) -> None:
    result = _cli("start", LAB, "--device", "SW1", input=f"connect R1\n{ending}")
    assert result.exit_code == 0, result.output
    snapshot, _state = load_session(LAB)
    assert snapshot.hostname == "R1"
    assert "R1>" in _cli("resume", LAB, input="exit\n").output


def test_autosave_records_the_device_before_the_session_ends() -> None:
    from netlab.ios import run_console

    scenario = load_scenario_file(SCENARIOS_DIR / "vlan" / f"{LAB}.yaml")
    events: list[str] = []
    run_console(
        build_initial_state(scenario),
        "SW1",
        iter(["connect R1", "connect R1", "connect"]),
        on_connect=lambda device: events.append(f"connect {device}"),
        on_success=lambda: events.append("save"),
    )
    assert events == ["connect R1", "save", "save", "save"]


def test_banner_mentions_connect() -> None:
    result = _cli("start", LAB, "--device", "SW1", input="exit\n")
    assert "Switch device: 'connect <device>' (R1, SW1, PC-A, PC-B)" in result.output
