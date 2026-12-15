"""``do``, ``no vlan`` and ``no switchport ...``: checking and undoing work."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.core.enums import ConfigMode, SwitchportMode, TrunkEncapsulation
from netlab.devices.interface import ALL_VLANS
from netlab.ios.machine import CliSession
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

SCENARIO = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"


def _session(hostname: str, *commands: str) -> CliSession:
    scenario = load_scenario_file(SCENARIO)
    session = CliSession(build_initial_state(scenario), hostname, scenario=scenario)
    for command in ("enable", "configure terminal", *commands):
        assert session.execute(command) == ""
    return session


class TestDo:
    @pytest.mark.parametrize("enter", [(), ("vlan 10",), ("interface gi0/2",)])
    def test_runs_show_without_leaving_the_mode(self, enter: tuple[str, ...]) -> None:
        session = _session("SW1", *enter)
        before = (session.mode, session.context)
        assert "VLAN Name" in session.execute("do show vlan brief")
        assert "VLAN Name" in session.execute("DO sh vl b")
        assert (session.mode, session.context) == before

    def test_runs_copy_and_submit(self) -> None:
        session = _session("SW1", "interface gi0/2")
        assert "[OK]" in session.execute("do copy run start")
        assert session.device.startup_config is not None
        assert "Final Score" in session.execute("do submit")
        assert session.mode is ConfigMode.INTERFACE_CONFIG

    @pytest.mark.parametrize("command", ["do exit", "do disable", "do conf t", "do connect R1"])
    def test_refuses_commands_that_change_mode(self, command: str) -> None:
        session = _session("SW1", "interface gi0/2")
        assert session.execute(command) == "% Invalid input detected at '^' marker.\n   ^"
        assert session.device.node_id == "SW1"
        assert session.mode is ConfigMode.INTERFACE_CONFIG

    def test_errors_point_into_the_full_line(self) -> None:
        session = _session("SW1")
        assert session.execute("do").startswith("% Incomplete command.")
        assert session.execute("do show bogus").endswith("\n        ^")
        router = _session("R1")
        assert router.execute("do show vlan brief").endswith("\n        ^")

    def test_is_not_an_exec_command(self) -> None:
        session = _session("SW1", "end")
        assert session.execute("do show vlan brief").startswith("% Invalid input")


class TestNoVlan:
    def test_removes_the_vlan_but_not_the_port_assignment(self) -> None:
        """As on IOS: the port stays in the missing VLAN and drops off the table."""
        session = _session(
            "SW1", "interface gi0/2", "switchport mode access",
            "switchport access vlan 10", "no vlan 10",
        )
        assert session.mode is ConfigMode.GLOBAL_CONFIG
        assert 10 not in session.device.vlans
        assert session.device.get_interface("gi0/2").access_vlan == 10
        assert "Gi0/2" not in session.execute("do show vlan brief")

    def test_from_inside_the_vlan_itself(self) -> None:
        session = _session("SW1", "vlan 10", "no vlan 10")
        assert session.prompt() == "SW1(config)#"
        assert session.execute("name GHOST").startswith("% Invalid input")

    def test_default_vlan_is_protected(self) -> None:
        session = _session("SW1")
        assert session.execute("no vlan 1") == "% Default VLAN 1 may not be deleted."
        assert 1 in session.device.vlans

    def test_missing_vlan_is_silently_fine(self) -> None:
        assert _session("SW1").execute("no vlan 99") == ""

    def test_switches_only(self) -> None:
        assert _session("R1").execute("no vlan 10").startswith("% Invalid input")


class TestNoSwitchport:
    CONFIGURE = (
        "interface gi0/1", "switchport trunk encapsulation dot1q",
        "switchport mode trunk", "switchport access vlan 10",
        "switchport trunk native vlan 99", "switchport trunk allowed vlan 10,20",
    )

    @pytest.mark.parametrize(
        ("command", "field", "default"),
        [
            ("no switchport mode", "switchport_mode", SwitchportMode.NONE),
            ("no switchport mode trunk", "switchport_mode", SwitchportMode.NONE),
            ("no switchport access vlan", "access_vlan", 1),
            ("no switchport access vlan 10", "access_vlan", 1),
            ("no switchport trunk native vlan", "native_vlan", 1),
            ("no switchport trunk native vlan 99", "native_vlan", 1),
            ("no switchport trunk allowed vlan", "allowed_vlans", set(ALL_VLANS)),
            ("no switchport trunk encapsulation", "trunk_encapsulation",
             TrunkEncapsulation.NEGOTIATE),
        ],
    )
    def test_restores_only_that_default(
        self, command: str, field: str, default: object
    ) -> None:
        session = _session("SW1", *self.CONFIGURE)
        before = session.device.get_interface("gi0/1").model_dump()
        assert before[field] != default
        assert session.execute(command) == ""
        assert session.device.get_interface("gi0/1").model_dump() == {
            **before, field: default,
        }

    def test_switches_only(self) -> None:
        session = _session("R1", "interface gi0/0/0")
        assert session.execute("no switchport mode").startswith("% Invalid input")


class TestEncapsulation:
    def test_survives_access_mode_and_reload(self) -> None:
        session = _session(
            "SW1", "interface gi0/1", "switchport trunk encapsulation dot1q",
            "switchport mode trunk", "switchport mode access",
        )
        save_session("ccna-vlan-001", "SW1", session._state)
        _snapshot, restored = load_session("ccna-vlan-001")
        interface = restored.device("SW1").get_interface("gi0/1")
        assert interface.switchport_mode is SwitchportMode.ACCESS
        assert interface.trunk_encapsulation is TrunkEncapsulation.DOT1Q

    def test_running_config_lists_it_before_the_mode(self) -> None:
        session = _session(
            "SW1", "interface gi0/1", "switchport mode trunk",
            "switchport trunk encapsulation dot1q",
        )
        config = session.execute("do show running-config")
        encapsulation = config.index("switchport trunk encapsulation dot1q")
        assert encapsulation < config.index("switchport mode trunk")
