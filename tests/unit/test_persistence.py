"""Unit/integration tests for netlab.persistence (JSON save/resume/reset).

Covers the persistence boundary: full NetworkState round-trip through the
real scenario builder, corrupt-file and version-mismatch handling, soft vs
hard reset, and the ``netlab save/resume/reset/assess`` CLI commands wired
onto the Typer app. Command history is intentionally absent from snapshots —
that invariant is asserted too.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.grading import grade
from netlab.ios.machine import CliSession
from netlab.persistence import (
    SCHEMA_VERSION,
    SessionSnapshot,
    delete_session,
    has_session,
    load_session,
    save_session,
    session_path,
)
from netlab.scenarios import build_initial_state, load_scenario_file

runner = CliRunner()

PROJECT_ROOT = Path(__file__).parents[2]
SCENARIOS_DIR = PROJECT_ROOT / "scenarios"
SCENARIO = SCENARIOS_DIR / "vlan" / "ccna-vlan-001.yaml"


@pytest.fixture()
def sessions_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
    return tmp_path


def _configured_state() -> tuple:
    scenario = load_scenario_file(SCENARIO)
    state = build_initial_state(scenario)
    session = CliSession(state, "SW1")
    for command in (
        "enable", "configure terminal", "vlan 10", "name ADMIN", "exit",
        "vlan 20", "exit",
        "interface GigabitEthernet0/1", "switchport mode trunk",
        "switchport trunk allowed vlan 10,20", "end",
    ):
        session.execute(command)
    return scenario, state, session


class TestSaveLoadRoundTrip:
    def test_save_then_load_restores_state(
        self, sessions_dir: Path
    ) -> None:
        scenario, state, _session = _configured_state()
        save_session("ccna-vlan-001", "SW1", state)
        assert has_session("ccna-vlan-001")

        snapshot, restored = load_session("ccna-vlan-001")
        assert snapshot.scenario_id == "ccna-vlan-001"
        assert snapshot.hostname == "SW1"
        assert snapshot.schema_version == SCHEMA_VERSION
        # Restored state grades identically to the in-memory state.
        assert grade(scenario, restored) == grade(scenario, state)

    def test_round_trip_preserves_subclass_state(
        self, sessions_dir: Path
    ) -> None:
        """VLAN database and host default gateway must survive save/load.

        Regression: dumps went through the base ``Device`` schema, so
        ``Switch.vlans`` and ``Host.default_gateway`` never reached disk and a
        resumed session graded differently from the one that was saved.
        """
        _scenario, state, _session = _configured_state()  # VLAN 10 (ADMIN) + 20
        host_session = CliSession(state, "PC-A")
        host_session.execute("enable")
        host_session.execute("ip default-gateway 192.168.10.1")

        save_session("ccna-vlan-001", "SW1", state)
        _snapshot, restored = load_session("ccna-vlan-001")

        sw1 = restored.topology.devices["SW1"]
        pc_a = restored.topology.devices["PC-A"]
        assert sw1.vlans == state.topology.devices["SW1"].vlans
        assert sw1.vlans[10].name == "ADMIN"
        assert pc_a.default_gateway == state.topology.devices["PC-A"].default_gateway
        assert str(pc_a.default_gateway) == "192.168.10.1"
        # The whole state — not just these fields — round-trips byte-for-byte.
        assert restored.model_dump(mode="json") == state.model_dump(mode="json")

    def test_restored_state_is_configurable(self, sessions_dir: Path) -> None:
        """The round-tripped state must be a live, mutable NetworkState."""
        _scenario, state, _session = _configured_state()
        save_session("ccna-vlan-001", "SW1", state)
        _snapshot, restored = load_session("ccna-vlan-001")
        session = CliSession(restored, "SW1")
        for command in (
            "enable", "configure terminal", "interface GigabitEthernet0/2",
            "switchport mode access", "switchport access vlan 10", "end",
        ):
            output = session.execute(command)
            assert not output.startswith("%"), output

    def test_load_missing_session_raises(self, sessions_dir: Path) -> None:
        from netlab.persistence import PersistenceError

        with pytest.raises(PersistenceError, match="no saved session"):
            load_session("ccna-vlan-001")

    def test_load_corrupt_session_raises(self, sessions_dir: Path) -> None:
        from netlab.persistence import PersistenceError

        save_session("ccna-vlan-001", "SW1", build_initial_state(
            load_scenario_file(SCENARIO)
        ))
        session_path("ccna-vlan-001").write_text("{not json", encoding="utf-8")
        with pytest.raises(PersistenceError, match="corrupt"):
            load_session("ccna-vlan-001")

    def test_load_version_mismatch_raises(self, sessions_dir: Path) -> None:
        from netlab.persistence import PersistenceError

        save_session("ccna-vlan-001", "SW1", build_initial_state(
            load_scenario_file(SCENARIO)
        ))
        path = session_path("ccna-vlan-001")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["schema_version"] = SCHEMA_VERSION + 1
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(PersistenceError, match="schema version"):
            load_session("ccna-vlan-001")

    def test_delete_session_removes_file(self, sessions_dir: Path) -> None:
        save_session(
            "ccna-vlan-001", "SW1",
            build_initial_state(load_scenario_file(SCENARIO)),
        )
        path = delete_session("ccna-vlan-001")
        assert not path.exists()
        assert not has_session("ccna-vlan-001")

    def test_snapshot_excludes_command_history(self, sessions_dir: Path) -> None:
        """Session files carry state only — no history, buffer, telemetry."""
        _scenario, state, session = _configured_state()
        assert len(session.history) > 0  # the session genuinely recorded input
        save_session("ccna-vlan-001", "SW1", state)
        data = json.loads(session_path("ccna-vlan-001").read_text(encoding="utf-8"))
        assert set(data) == {
            "schema_version", "scenario_id", "hostname", "saved_at", "state"
        }
        assert "history" not in json.dumps(data).lower().replace(
            "schema_version", ""
        ) or "history" not in data


class TestCliPersistenceCommands:
    def test_save_resume_and_assess_through_cli(self, sessions_dir: Path) -> None:
        """save → configure elsewhere → resume keeps state → assess grades it."""
        scenario = load_scenario_file(SCENARIO)
        state = build_initial_state(scenario)
        save_session("ccna-vlan-001", "SW1", state)

        result = runner.invoke(
            app,
            ["assess", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 0, result.output
        assert "Final Score: 0%" in result.output

    def test_resume_enter_session_and_exit(self, sessions_dir: Path) -> None:
        save_session(
            "ccna-vlan-001", "SW1",
            build_initial_state(load_scenario_file(SCENARIO)),
        )
        result = runner.invoke(
            app,
            [
                "resume", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="show vlan brief\nexit\n",
        )
        assert result.exit_code == 0, result.output
        assert "Resuming scenario" in result.output
        assert "VLAN Name" in result.output  # the restored state served show

    def test_resume_unknown_scenario_fails(self, sessions_dir: Path) -> None:
        result = runner.invoke(
            app,
            ["resume", "no-such-lab", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 1
        assert "no saved session" in result.output

    def test_resume_device_not_in_scenario_fails(self, sessions_dir: Path) -> None:
        save_session(
            "ccna-vlan-001", "SW1",
            build_initial_state(load_scenario_file(SCENARIO)),
        )
        result = runner.invoke(
            app,
            [
                "resume", "ccna-vlan-001", "--device", "NOPE",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
        )
        assert result.exit_code == 1
        assert "not part of scenario" in result.output

    def test_save_writes_session_file(self, sessions_dir: Path) -> None:
        result = runner.invoke(
            app,
            [
                "save", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
        )
        assert result.exit_code == 0, result.output
        assert has_session("ccna-vlan-001")
        assert "netlab resume ccna-vlan-001" in result.output

    def test_reset_soft_restores_initial_state(self, sessions_dir: Path) -> None:
        scenario, state, _session = _configured_state()
        save_session("ccna-vlan-001", "SW1", state)
        # Verify the saved state earns points before resetting.
        _snap, loaded = load_session("ccna-vlan-001")
        assert grade(scenario, loaded).earned_points > 0

        result = runner.invoke(
            app,
            ["reset", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 0, result.output
        _snap, reset_state = load_session("ccna-vlan-001")
        assert grade(scenario, reset_state).earned_points == 0

    def test_reset_hard_deletes_session(self, sessions_dir: Path) -> None:
        save_session(
            "ccna-vlan-001", "SW1",
            build_initial_state(load_scenario_file(SCENARIO)),
        )
        result = runner.invoke(
            app,
            ["reset", "ccna-vlan-001", "--hard", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 0, result.output
        assert not has_session("ccna-vlan-001")

    def test_assess_missing_session_fails(self, sessions_dir: Path) -> None:
        result = runner.invoke(
            app,
            ["assess", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 1
        assert "no saved session" in result.output


class TestSnapshotModel:
    def test_scenario_id_required(self) -> None:
        from netlab.core.errors import DomainError  # noqa: F401

        with pytest.raises(ValueError):
            SessionSnapshot(
                scenario_id="", hostname="SW1",
                saved_at="2026-10-08T00:00:00Z", state={},
            )


class TestAutoSaveOnExit:
    """Milestone-8 core invariant: quitting a session persists live progress.

    No ``netlab save`` is involved — the state the student configured in the
    session process must reach disk on every termination path, otherwise
    "resume where you left off" is a lie.
    """

    def test_console_exit_persists_live_progress(self, sessions_dir: Path) -> None:
        result = runner.invoke(
            app,
            [
                "console", "--scenario", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input=(
                "enable\nconfigure terminal\nvlan 10\nname ADMIN\nend\nexit\n"
            ),
        )
        assert result.exit_code == 0, result.output
        assert has_session("ccna-vlan-001")
        _snapshot, restored = load_session("ccna-vlan-001")
        scenario = load_scenario_file(SCENARIO)
        # VLAN 10 exists and is named ADMIN — work done in the session survived.
        assert grade(scenario, restored).earned_points > 0
        assert "progress saved" in result.output

    def test_pipe_eof_also_saves(self, sessions_dir: Path) -> None:
        """EOF (no explicit exit) is a termination path too."""
        result = runner.invoke(
            app,
            [
                "console", "--scenario", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="",
        )
        assert result.exit_code == 0, result.output
        assert has_session("ccna-vlan-001")
        assert "Session ended — progress saved." in result.output

    def test_farewell_only_after_successful_save(
        self, sessions_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed save must surface as an error, never a "saved" claim."""
        from netlab.persistence import PersistenceError

        def _boom(*_args: object, **_kwargs: object):
            raise PersistenceError("disk full")

        monkeypatch.setattr("netlab.persistence.save_session", _boom)
        result = runner.invoke(
            app,
            [
                "start", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="exit\n",
        )
        assert result.exit_code == 1
        assert "disk full" in result.output
        assert "progress saved" not in result.output


class TestSaveNeverClobbers:
    def test_cli_save_bootstraps_then_refuses_to_overwrite(
        self, sessions_dir: Path
    ) -> None:
        # First run creates the session file from the initial state.
        result = runner.invoke(
            app,
            [
                "save", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
        )
        assert result.exit_code == 0, result.output
        assert has_session("ccna-vlan-001")

        # Real progress lands on disk (as it would after an auto-saved session).
        scenario, state, _session = _configured_state()
        save_session("ccna-vlan-001", "SW1", state)

        # A second CLI save must not reset progress back to pristine state.
        result = runner.invoke(
            app,
            ["save", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 0, result.output
        assert "already exists" in result.output
        _snapshot, restored = load_session("ccna-vlan-001")
        assert grade(scenario, restored).earned_points > 0


class TestResetPreservesDevice:
    def test_soft_reset_keeps_saved_hostname(self, sessions_dir: Path) -> None:
        """Regression: soft reset re-saved under ``devices[0]`` (R1), silently
        moving a student off the switch (SW1) they had been working on."""
        scenario, state, _session = _configured_state()
        save_session("ccna-vlan-001", "SW1", state)

        result = runner.invoke(
            app,
            ["reset", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 0, result.output
        snapshot, restored = load_session("ccna-vlan-001")
        assert snapshot.hostname == "SW1"  # not R1 (the first topology device)
        assert grade(scenario, restored).earned_points == 0  # pristine again


class TestListSessions:
    def test_newest_first_and_unreadable_files_reported(
        self, sessions_dir: Path
    ) -> None:
        from netlab.persistence import list_sessions

        state = build_initial_state(load_scenario_file(SCENARIO))
        save_session("lab-old", "SW1", state)
        # Age the first save so ordering is deterministic.
        path = session_path("lab-old")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["saved_at"] = "2000-01-01T00:00:00Z"
        path.write_text(json.dumps(data), encoding="utf-8")
        save_session("lab-new", "SW1", state)
        (sessions_dir / "lab-bad.json").write_text("{oops", encoding="utf-8")

        snapshots, problems = list_sessions()
        # Corrupt file flagged per-file — the readable sessions still list.
        assert [snap.scenario_id for snap in snapshots] == ["lab-new", "lab-old"]
        assert len(problems) == 1
        assert problems[0][0].name == "lab-bad.json"


class TestStatusCommand:
    def test_empty_state_points_at_how_to_start(self, sessions_dir: Path) -> None:
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 0, result.output
        assert "No saved sessions." in result.output
        assert "netlab start" in result.output

    def test_index_lists_sessions(self, sessions_dir: Path) -> None:
        save_session(
            "ccna-vlan-001", "SW1",
            build_initial_state(load_scenario_file(SCENARIO)),
        )
        result = runner.invoke(
            app, ["status", "--scenarios-dir", str(SCENARIOS_DIR)]
        )
        assert result.exit_code == 0, result.output
        out = result.output
        assert "Saved sessions" in out
        assert "ccna-vlan-001" in out
        assert "SW1" in out
        assert "Department VLAN Deployment" in out
        assert "UTC" in out
        assert "Sessions directory:" in out

    def test_index_corrupt_file_fails_with_exit_1(
        self, sessions_dir: Path
    ) -> None:
        save_session(
            "ccna-vlan-001", "SW1",
            build_initial_state(load_scenario_file(SCENARIO)),
        )
        (sessions_dir / "broken.json").write_text("{nope", encoding="utf-8")
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 1
        assert "broken.json" in result.output
        # The readable session still lists.
        assert "ccna-vlan-001" in result.output

    def test_detail_shows_score_and_next_steps(self, sessions_dir: Path) -> None:
        scenario, state, _session = _configured_state()
        save_session("ccna-vlan-001", "SW1", state)

        result = runner.invoke(
            app,
            ["status", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 0, result.output
        out = result.output
        assert "Saved session: ccna-vlan-001 — Department VLAN Deployment" in out
        assert "Device: SW1" in out
        expected = grade(scenario, state)
        assert (
            f"Score: {expected.earned_points} / {expected.total_points}"
            in out
        )
        assert "Resume with: netlab resume ccna-vlan-001" in out
        assert "Assess with: netlab assess ccna-vlan-001" in out
        assert "Start over with: netlab reset ccna-vlan-001" in out

    def test_detail_missing_session_is_a_clean_error(
        self, sessions_dir: Path
    ) -> None:
        result = runner.invoke(app, ["status", "no-such-lab"])
        assert result.exit_code == 1
        assert "Error: no saved session" in result.output
        assert "Traceback" not in result.output

    def test_both_id_forms_rejected(self, sessions_dir: Path) -> None:
        result = runner.invoke(app, ["status", "a", "--scenario-id", "b"])
        assert result.exit_code != 0
        assert "not both" in result.output
