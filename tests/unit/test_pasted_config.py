"""Configuration pastes the way it does on IOS.

Global commands work from inside a sub-mode, and ``!`` lines are comments.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.core.enums import ConfigMode
from netlab.grading import grade
from netlab.ios import run_console
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file

SCENARIO = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"

PASTE = """\
enable
configure terminal
!
vlan 10
 name ADMIN
vlan 20
 name SALES
!
interface GigabitEthernet0/1
 switchport mode trunk
 switchport trunk allowed vlan 10,20
interface GigabitEthernet0/2
 switchport mode access
 switchport access vlan 10
!
interface GigabitEthernet0/3
 switchport mode access
 switchport access vlan 20
! connect is not IOS, but belongs to the same transcript
connect R1
enable
configure terminal
interface GigabitEthernet0/0/0.10
 encapsulation dot1q 10
 ip address 192.168.10.1 255.255.255.0
interface GigabitEthernet0/0/0.20
 encapsulation dot1q 20
 ip address 192.168.20.1 255.255.255.0
end
"""


def _session(hostname: str = "SW1", *commands: str) -> CliSession:
    session = CliSession(build_initial_state(load_scenario_file(SCENARIO)), hostname)
    for command in ("enable", "configure terminal", *commands):
        assert session.execute(command) == ""
    return session


def test_pasted_configuration_applies_without_errors() -> None:
    scenario = load_scenario_file(SCENARIO)
    state = build_initial_state(scenario)
    output: list[str] = []
    run_console(state, "SW1", iter(PASTE.splitlines()), output.append)
    assert not [text for text in output if text.startswith("%")]
    failed = {result.requirement_id for result in grade(scenario, state).failed_checks}
    assert failed == {  # only the PCs are left
        "pc-a-ip", "pc-a-gateway", "pc-b-ip", "pc-b-gateway", "pc-a-reaches-pc-b",
    }


def test_interface_to_interface() -> None:
    session = _session("SW1", "interface gi0/1", "interface gi0/2", "description two")
    assert session.context == "GigabitEthernet0/2"
    assert session.device.get_interface("gi0/1").description == "Uplink-to-R1"
    assert session.device.get_interface("gi0/2").description == "two"


def test_vlan_and_interface_modes_cross_over() -> None:
    session = _session("SW1", "vlan 10", "interface gi0/2", "vlan 20", "name SALES")
    assert session.prompt() == "SW1(config-vlan)#"
    assert session.device.vlans[20].name == "SALES"
    assert session.device.vlans[10].name == ""


def test_hostname_returns_to_global_configuration() -> None:
    session = _session("SW1", "interface gi0/2", "hostname CORE")
    assert session.prompt() == "CORE(config)#"
    assert session.context is None


def test_exit_still_leaves_only_the_sub_mode() -> None:
    session = _session("SW1", "interface gi0/2", "exit")
    assert session.mode is ConfigMode.GLOBAL_CONFIG


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("interface", "% Incomplete command.\n^"),  # as in global configuration
        ("vlan 9999", "% Invalid input detected at '^' marker.\n     ^"),
        ("switchport mode bogus", "% Invalid input detected at '^' marker.\n                ^"),
        ("nonsense", "% Invalid input detected at '^' marker.\n^"),
        ("show vlan brief", "% Invalid input detected at '^' marker.\n^"),
    ],
)
def test_errors_stay_precise_and_keep_the_sub_mode(command: str, expected: str) -> None:
    session = _session("SW1", "interface gi0/2")
    assert session.execute(command) == expected
    assert session.mode is ConfigMode.INTERFACE_CONFIG
    assert session.context == "GigabitEthernet0/2"


def test_rejected_global_command_keeps_the_sub_mode() -> None:
    session = _session("R1", "interface gi0/0/0")
    assert session.execute("interface gi0/9.5").startswith("% Invalid interface")
    assert session.mode is ConfigMode.INTERFACE_CONFIG
    assert session.context == "GigabitEthernet0/0/0"


def test_device_gating_still_applies() -> None:
    session = _session("R1", "interface gi0/0/0")
    assert session.execute("vlan 10").startswith("% Invalid input")


def test_comment_lines_do_nothing_in_any_mode() -> None:
    state = build_initial_state(load_scenario_file(SCENARIO))
    session = CliSession(state, "SW1")
    assert session.execute("! note") == ""
    assert not session.history
    saves: list[None] = []
    run_console(state, "SW1", iter(["! note", "!"]), on_success=lambda: saves.append(None))
    assert not saves
