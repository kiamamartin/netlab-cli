"""A student's work is never lost, locked out, or silently replaced.

Each class pins one way progress used to disappear: ``start`` over a saved
lab, renaming a device, a rejected command that still mutated state, a
process that dies mid-session, and ``reset --all`` run outside the repo.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.grading import grade
from netlab.ios.machine import CliSession, run_console
from netlab.ios.transitions import SessionExit
from netlab.persistence import (
    PersistenceError,
    has_session,
    load_session,
    save_session,
    session_path,
)
from netlab.scenarios import build_initial_state, load_scenario_file

runner = CliRunner()

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
SCENARIO = SCENARIOS_DIR / "vlan" / "ccna-vlan-001.yaml"
LAB = "ccna-vlan-001"


def _state():
    return build_initial_state(load_scenario_file(SCENARIO))


def _run(state, hostname: str, *commands: str) -> list[str]:
    session = CliSession(state, hostname)
    return [session.execute(command) for command in commands]


def _cli(*args: str, input: str = ""):
    return runner.invoke(app, [*args, "--scenarios-dir", str(SCENARIOS_DIR)], input=input)


def _save_progress() -> None:
    state = _state()
    _run(state, "SW1", "enable", "conf t", "vlan 10", "name ADMIN")
    save_session(LAB, "SW1", state)


class TestStartNeverClobbers:
    @pytest.mark.parametrize("command", ["start", "console"])
    def test_refuses_when_progress_exists(self, command: str) -> None:
        _save_progress()
        before = session_path(LAB).read_bytes()
        result = _cli(command, LAB, "--device", "R1", input="exit\n")
        assert result.exit_code == 1
        assert f"netlab resume {LAB}" in result.output
        assert "--fresh" in result.output
        assert session_path(LAB).read_bytes() == before

    @pytest.mark.parametrize("command", ["start", "console"])
    def test_fresh_starts_over(self, command: str) -> None:
        _save_progress()
        result = _cli(command, LAB, "--device", "SW1", "--fresh", input="exit\n")
        assert result.exit_code == 0, result.output
        _snapshot, state = load_session(LAB)
        assert 10 not in state.device("SW1").vlans

    def test_fresh_replaces_an_unreadable_save(self) -> None:
        _save_progress()
        session_path(LAB).write_text("{broken", encoding="utf-8")
        assert _cli("start", LAB, "--device", "SW1", input="exit\n").exit_code == 1
        result = _cli("start", LAB, "--device", "SW1", "--fresh", input="exit\n")
        assert result.exit_code == 0, result.output
        load_session(LAB)


class TestRenamedDevice:
    def test_rename_survives_round_trip(self) -> None:
        state = _state()
        _run(state, "SW1", "enable", "conf t", "hostname CORE", "vlan 10", "name ADMIN")
        save_session(LAB, "SW1", state)
        _snapshot, restored = load_session(LAB)
        assert restored.device("SW1").hostname == "CORE"
        assert restored.model_dump(mode="json") == state.model_dump(mode="json")

    def test_rename_keeps_links_shows_and_grades(self) -> None:
        scenario = load_scenario_file(SCENARIO)
        state = _state()
        outputs = _run(
            state, "SW1", "enable", "conf t", "vlan 10", "name ADMIN", "exit",
            "interface gi0/1", "switchport mode trunk", "end",
        )
        assert not any(outputs)
        before = grade(scenario, state)
        assert before.earned_points > 0
        _run(state, "SW1", "enable", "conf t", "hostname CORE")
        assert grade(scenario, state) == before
        brief, trunk = _run(
            state, "SW1", "show ip interface brief", "show interfaces trunk"
        )
        assert "up" in brief
        assert "trunking" in trunk

    def test_rename_then_resume_through_cli(self) -> None:
        result = _cli(
            "start", LAB, "--device", "SW1",
            input="enable\nconf t\nhostname CORE\nend\nexit\nexit\n",
        )
        assert result.exit_code == 0, result.output
        result = _cli("resume", LAB, input="exit\n")
        assert result.exit_code == 0, result.output
        assert "CORE>" in result.output

    def test_save_written_before_device_ids_still_loads(self) -> None:
        """Saves a rename had already locked out become readable again."""
        state = _state()
        _run(state, "SW1", "enable", "conf t", "hostname CORE")
        path = save_session(LAB, "SW1", state)
        data = json.loads(path.read_text(encoding="utf-8"))
        for device in data["state"]["topology"]["devices"].values():
            del device["node_id"]
        path.write_text(json.dumps(data), encoding="utf-8")
        _snapshot, restored = load_session(LAB)
        assert restored.device("SW1").hostname == "CORE"


class TestCommandsAreAtomic:
    def test_failing_handler_leaves_state_untouched(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from netlab.core.errors import InvalidOperationError

        state = _state()
        session = CliSession(state, "SW1")
        for command in ("enable", "conf t", "interface gi0/1"):
            session.execute(command)
        before = state.model_dump(mode="json")

        def half_done(_argument: object) -> str:
            session.device.create_vlan(99)
            session.selected_interface().description = "half"
            raise InvalidOperationError("nope")

        monkeypatch.setitem(session._handlers, "shutdown", half_done)
        assert session.execute("shutdown").startswith("%")
        assert state.model_dump(mode="json") == before
        # The session still drives the live state after the rollback.
        session.execute("description works")
        assert state.device("SW1").get_interface("gi0/1").description == "works"

    def test_trunk_with_encapsulation_can_return_to_access(self) -> None:
        state = _state()
        outputs = _run(
            state, "SW1", "enable", "conf t", "interface gi0/1",
            "switchport mode trunk", "switchport trunk encapsulation dot1q",
            "switchport mode access",
        )
        assert not any(outputs)
        save_session(LAB, "SW1", state)
        load_session(LAB)

    @pytest.mark.parametrize("seed", range(10))
    def test_any_command_sequence_reloads(self, seed: int) -> None:
        rng = random.Random(seed)
        commands = [
            "enable", "conf t", "conf t", "end", "exit", "vlan 10", "vlan 20",
            "name ADMIN", "name " + "x" * 40, "hostname CORE", "hostname SW1",
            "interface gi0/1", "interface gi0/2", "interface gi0/0/0",
            "interface gi0/0/0.10", "interface gi0/9", "interface gi0/9.5",
            "encapsulation dot1q 10", "switchport mode trunk",
            "switchport mode access", "switchport trunk encapsulation dot1q",
            "switchport trunk encapsulation negotiate",
            "switchport access vlan 30", "switchport trunk native vlan 99",
            "switchport trunk allowed vlan 10,20",
            "switchport trunk allowed vlan remove 1-4094",
            "ip address 10.0.0.1 255.255.255.0", "ip address 10.0.0.1 /33",
            "no ip address", "ip default-gateway 10.0.0.254", "shutdown",
            "no shutdown", "description uplink", "copy run start",
        ]
        state = _state()
        sessions = [CliSession(state, name) for name in ("SW1", "R1", "PC-A")]
        for session in sessions:
            session.execute("enable")
            session.execute("conf t")
        for step in range(150):
            try:
                rng.choice(sessions).execute(rng.choice(commands))
            except SessionExit:
                pass
            if step % 25 == 24:
                save_session(LAB, "SW1", state)
                _snapshot, restored = load_session(LAB)
                assert restored.model_dump(mode="json") == state.model_dump(mode="json")


class TestSavedWhileWorking:
    def test_progress_is_on_disk_before_the_session_ends(self) -> None:
        """A killed process or closed terminal keeps everything typed so far."""
        seen: list[bool] = []

        def lines():
            yield from ("enable", "conf t", "vlan 10")
            _snapshot, state = load_session(LAB)
            seen.append(10 in state.device("SW1").vlans)
            raise RuntimeError("process died")

        from netlab.cli.app import _autosaver

        state = _state()
        with pytest.raises(RuntimeError):
            run_console(
                state, "SW1", lines(), on_success=_autosaver(LAB, lambda: "SW1", state)
            )
        assert seen == [True]

    def test_autosave_failure_warns_once_and_keeps_the_session_alive(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_args: object, **_kwargs: object):
            raise PersistenceError("disk full")

        monkeypatch.setattr("netlab.persistence.save_session", boom)
        result = _cli(
            "start", LAB, "--device", "SW1", input="enable\nconf t\nvlan 10\nend\n"
        )
        assert result.exit_code == 1
        assert result.output.count("Autosave failed") == 1
        assert "SW1(config-vlan)#" in result.output
        assert "progress saved" not in result.output

    def test_interrupted_write_keeps_the_previous_save(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _save_progress()
        before = session_path(LAB).read_bytes()

        def boom(*_args: object) -> None:
            raise OSError("interrupted")

        monkeypatch.setattr(os, "replace", boom)
        with pytest.raises(PersistenceError):
            save_session(LAB, "SW1", _state())
        assert session_path(LAB).read_bytes() == before
        assert [p.name for p in session_path(LAB).parent.iterdir()] == [f"{LAB}.json"]


class TestResetAllOutsideRepo:
    def test_honours_scenarios_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _save_progress()
        monkeypatch.chdir(tmp_path)
        result = _cli("reset", "--all")
        assert result.exit_code == 0, result.output
        _snapshot, state = load_session(LAB)
        assert 10 not in state.device("SW1").vlans

    def test_unknown_scenario_is_kept_and_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _save_progress()
        before = session_path(LAB).read_bytes()
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(
            app, ["reset", "--all", "--scenarios-dir", str(tmp_path)]
        )
        assert result.exit_code == 1
        assert LAB in result.output
        assert session_path(LAB).read_bytes() == before

    def test_hard_still_deletes_everything(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _save_progress()
        monkeypatch.chdir(tmp_path)
        assert runner.invoke(app, ["reset", "--all", "--hard"]).exit_code == 0
        assert not has_session(LAB)


class TestOneSessionPerLab:
    """Two live sessions on one lab would overwrite each other's saves."""

    @pytest.mark.parametrize(
        "args",
        [
            ("start", LAB, "--device", "R1", "--fresh"),
            ("console", LAB, "--device", "R1", "--fresh"),
            ("resume", LAB, "--device", "R1"),
            ("reset", LAB),
            ("reset", LAB, "--hard"),
            ("reset", "--all"),
            ("reset", "--all", "--hard"),
        ],
    )
    def test_refused_while_open_elsewhere(self, args: tuple[str, ...]) -> None:
        from netlab.persistence import session_lock

        _save_progress()
        before = session_path(LAB).read_bytes()
        with session_lock(LAB):
            result = _cli(*args, input="exit\n")
            assert result.exit_code == 1, result.output
            assert "open in another terminal" in result.output
            assert session_path(LAB).read_bytes() == before
        assert _cli(*args, input="exit\n").exit_code == 0

    def test_other_labs_and_read_only_commands_stay_available(self) -> None:
        from netlab.persistence import session_lock

        _save_progress()
        with session_lock(LAB):
            assert _cli("assess", LAB).exit_code == 0
            assert _cli("status", LAB).exit_code == 0
            other = _cli("start", "ccna-trunk-001", "--device", "SW1", input="exit\n")
            assert other.exit_code == 0, other.output
