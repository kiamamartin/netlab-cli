"""Broken labs are refused when they load; changed labs are pointed out."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.core.errors import ScenarioError
from netlab.persistence import load_session, save_session, session_path
from netlab.scenarios import build_initial_state, load_scenario_file, resolve_scenario

SOURCE = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"
LAB = "ccna-vlan-001"

Edit = Callable[[dict], None]


def _write(directory: Path, edit: Edit = lambda data: None, name: str = "lab.yaml") -> Path:
    data = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    edit(data)
    path = directory / name
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _requirement(data: dict, requirement_id: str) -> dict:
    return next(r for r in data["requirements"] if r["id"] == requirement_id)


def _cli(directory: Path, *args: str, input: str = ""):
    return CliRunner().invoke(app, [*args, "--scenarios-dir", str(directory)], input=input)


def _set(requirement_id: str, **fields: object) -> Edit:
    return lambda data: _requirement(data, requirement_id).update(fields)


def _section(**fields: object) -> Edit:
    return lambda data: data.update(fields)


def _ping(source: str, destination: str) -> Edit:
    return _section(verification=[
        {"id": "ping", "type": "connectivity", "source": source,
         "destination": destination, "expected": True}
    ])


class TestBrokenLabsAreRefused:
    @pytest.mark.parametrize(
        ("edit", "problem"),
        [
            (_set("vlan10-exists", device="SW9"), "vlan10-exists: unknown device 'SW9'"),
            (_set("sw1-gi0-1-trunk", interface="Gi0/7"),
             "sw1-gi0-1-trunk: SW1 has no interface 'GigabitEthernet0/7'"),
            (_set("r1-subif-10-ip", interface="Gi0/5.10"),
             "r1-subif-10-ip: R1 has no interface 'GigabitEthernet0/5' "
             "to create 'GigabitEthernet0/5.10' on"),
            (_set("vlan10-exists", device="R1"),
             "vlan10-exists: vlan_exists needs a switch, but R1 is a router"),
            (_set("pc-a-gateway", device="SW1"),
             "pc-a-gateway: host_gateway needs a pc or server, but SW1 is a switch"),
            (_set("r1-subif-10-encapsulation", device="PC-A", interface="Ethernet0"),
             "r1-subif-10-encapsulation: subinterface_encapsulation needs a router, "
             "but PC-A is a pc"),
            (_ping("PC-Z", "PC-B"), "verification ping: unknown source device 'PC-Z'"),
            (_ping("PC-A", "PC-Z"), "verification ping: unknown destination device 'PC-Z'"),
            (_section(initial_state={"vlans": [{"device": "SW9", "vlan_id": 10}]}), "SW9"),
            (_section(initial_state={"interfaces": [{"device": "SW1", "interface": "Gi0/9"}]}),
             "GigabitEthernet0/9"),
            (lambda data: data["topology"]["links"][0].update(source="R1:Gi0/3"),
             "GigabitEthernet0/3"),
        ],
    )
    def test_at_load(self, tmp_path: Path, edit: Edit, problem: str) -> None:
        path = _write(tmp_path, edit)
        with pytest.raises(ScenarioError) as caught:
            load_scenario_file(path)
        assert problem in str(caught.value)
        assert str(caught.value).startswith(f"{path}: ")

    def test_all_problems_are_reported_together(self, tmp_path: Path) -> None:
        def edit(data: dict) -> None:
            _set("vlan10-exists", device="SW9")(data)
            _set("sw1-gi0-1-trunk", interface="Gi0/7")(data)

        with pytest.raises(ScenarioError) as caught:
            load_scenario_file(_write(tmp_path, edit))
        assert "SW9" in str(caught.value)
        assert "GigabitEthernet0/7" in str(caught.value)

    def test_interfaces_a_student_creates_are_allowed(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _set("r1-subif-10-ip", interface="Loopback0"))
        assert load_scenario_file(path).id == LAB

    def test_list_reports_it_and_start_says_why(self, tmp_path: Path) -> None:
        _write(tmp_path, _set("vlan10-exists", device="SW9"))
        assert "unknown device 'SW9'" in _cli(tmp_path, "list").output
        result = _cli(tmp_path, "start", LAB)
        assert result.exit_code == 1
        assert "not found" in result.output
        assert "unknown device 'SW9'" in result.output
        assert "Traceback" not in result.output

    def test_a_broken_neighbour_does_not_block_a_good_lab(self, tmp_path: Path) -> None:
        _write(tmp_path)
        _write(tmp_path, _set("vlan10-exists", device="SW9"), name="broken.yaml")
        assert resolve_scenario(tmp_path, LAB)[1].id == LAB


class TestChangedLabs:
    WARNING = f"{LAB} has changed since you started it (version 2, now 3)"

    @pytest.fixture()
    def changed(self, tmp_path: Path) -> Path:
        """A session started on version 2 of a lab that is now version 3."""
        _write(tmp_path, _section(version=2))
        result = _cli(tmp_path, "start", LAB, "--device", "SW1", input="exit\n")
        assert result.exit_code == 0, result.output
        _write(tmp_path, _section(version=3))
        return tmp_path

    @pytest.mark.parametrize("command", ["resume", "assess", "status"])
    def test_warns_and_carries_on(self, changed: Path, command: str) -> None:
        result = _cli(changed, command, LAB, input="exit\n")
        assert result.exit_code == 0, result.output
        assert self.WARNING in result.output
        assert f"netlab reset {LAB}" in result.output

    def test_keeps_warning_until_reset(self, changed: Path) -> None:
        for _ in range(2):
            assert self.WARNING in _cli(
                changed, "resume", LAB, input="enable\nexit\nexit\n"
            ).output
        assert _cli(changed, "reset", LAB).exit_code == 0
        assert "has changed" not in _cli(changed, "assess", LAB).output

    @pytest.mark.parametrize("command", ["start", "save"])
    def test_silent_when_unchanged(self, tmp_path: Path, command: str) -> None:
        _write(tmp_path, _section(version=2))
        _cli(tmp_path, command, LAB, "--device", "SW1", input="exit\n")
        assert load_session(LAB)[0].scenario_version == 2
        assert "has changed" not in _cli(tmp_path, "assess", LAB).output

    def test_saves_without_a_version_still_load_silently(self, tmp_path: Path) -> None:
        state = build_initial_state(load_scenario_file(_write(tmp_path)))
        save_session(LAB, "SW1", state)
        assert "scenario_version" not in json.loads(session_path(LAB).read_text())
        for command in ("assess", "resume"):
            result = _cli(tmp_path, command, LAB, input="exit\n")
            assert result.exit_code == 0, result.output
            assert "has changed" not in result.output
