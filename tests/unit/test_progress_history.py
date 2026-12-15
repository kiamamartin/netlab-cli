"""Submit history: what is recorded, what survives, and what ``progress`` says."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from textual.pilot import Pilot
from typer.testing import CliRunner

from netlab.cli import app as cli
from netlab.cli.fullscreen import LabApp
from netlab.grading import grade
from netlab.grading.registry import registered_types
from netlab.ios.machine import CliSession
from netlab.persistence import sessions_dir
from netlab.scenarios import build_initial_state, discover_scenarios
from netlab.scenarios.schema import InterfaceModeRequirement
from netlab.telemetry import (
    _TOPICS,
    CheckRecord,
    HistoryError,
    Submit,
    history_path,
    load_submits,
    record_submit,
    topic_of,
    topic_progress,
)
from tests.unit.test_fullscreen import _drive, _log, _type

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
LABS = {s.id: s for _path, s in discover_scenarios(SCENARIOS_DIR)[0]}
LAB, OTHER = "ccna-route-001", "ccna-tshoot-001"
R1 = ["enable", "conf t", "int gi0/0/0", "ip address 10.0.0.1 255.255.255.252", "no shut",
      "ip route 192.168.20.0 255.255.255.0 10.0.0.2", "end"]
R2 = ["connect r2", "enable", "conf t", "int gi0/0/0", "ip address 10.0.0.2 255.255.255.252",
      "no shut", "ip route 192.168.10.0 255.255.255.0 10.0.0.1", "end"]


def _run(*args: str, commands: list[str] | None = None, code: int = 0) -> str:
    result = CliRunner().invoke(
        cli.app,
        [*args, "--scenarios-dir", str(SCENARIOS_DIR)],
        input="\n".join(commands or []) + "\n",
    )
    assert result.exit_code == code, result.output
    return result.output


def _scores(lab: str | None = None) -> list[int]:
    return [submit.percentage for submit in load_submits(lab)]


def _solve() -> None:
    _run("start", LAB, commands=["enable", "submit", *R1[1:], "submit --hints", *R2, "submit"])


class TestRecording:
    def test_submits_in_a_session(self) -> None:
        _solve()
        assert _scores() == [0, 15, 100]
        assert [submit.hints for submit in load_submits()] == [False, True, False]

    def test_assess_outside_a_session(self) -> None:
        _run("save", LAB)
        _run("assess", LAB, "--hints")
        assert [(s.percentage, s.hints) for s in load_submits()] == [(0, True)]

    def test_full_screen_key_and_command(self) -> None:
        lab = LABS[LAB]
        app = LabApp(
            lab, build_initial_state(lab), "R1", save=lambda hostname: None,
            record=lambda assessment, hints: record_submit(lab, assessment, hints=hints),
        )

        async def script(pilot: Pilot) -> None:
            await pilot.press("f5", "f6")
            await _type(pilot, "enable", "submit")

        _drive(app, script)
        assert [submit.hints for submit in load_submits()] == [False, True, False]

    def test_looking_at_scores_is_not_a_submit(self) -> None:
        _run("save", LAB)
        _run("list")
        _run("status", LAB)
        _run("progress")
        assert load_submits() == []
        assert not history_path().exists()

    @pytest.mark.parametrize(
        "command",
        [("reset", LAB), ("reset", LAB, "--hard"), ("reset", "--all", "--hard"),
         ("start", LAB, "--fresh")],
    )
    def test_starting_over_keeps_the_history(self, command: tuple[str, ...]) -> None:
        _solve()
        _run(*command)
        assert _scores() == [0, 15, 100]

    def test_the_history_is_not_taken_for_a_session(self) -> None:
        _solve()
        assert "history" not in _run("status").replace(str(sessions_dir()), "")


class TestBrokenHistory:
    """The lab matters more than the history."""

    @pytest.fixture(autouse=True)
    def _corrupt(self) -> None:
        history_path().write_text("this is not a database " * 50, encoding="utf-8")

    def test_the_report_still_comes(self) -> None:
        output = _run("start", LAB, commands=["enable", "submit"])
        assert "This submit is not in your history" in output
        assert "Score: 0 / 100" in output
        assert "progress saved" in output

    def test_full_screen_says_so_and_goes_on(self) -> None:
        lab = LABS[LAB]
        app = LabApp(
            lab, build_initial_state(lab), "R1", save=lambda hostname: None,
            record=lambda assessment, hints: record_submit(lab, assessment, hints=hints),
        )

        async def script(pilot: Pilot) -> None:
            await pilot.press("f5")
            await pilot.pause()
            assert "This submit is not in your history" in _log(app)
            assert "To fix" in _log(app)

        _drive(app, script)

    def test_progress_reports_it(self) -> None:
        assert "could not use the submit history" in _run("progress", code=1)


def test_a_newer_history_is_left_alone() -> None:
    lab = LABS[LAB]
    assessment = grade(lab, build_initial_state(lab))
    record_submit(lab, assessment)
    database = sqlite3.connect(history_path())
    database.execute("PRAGMA user_version = 99")
    database.close()
    for action in (load_submits, lambda: record_submit(lab, assessment)):
        with pytest.raises(HistoryError, match="newer version"):
            action()


def test_grading_works_without_a_history() -> None:
    lab = LABS[LAB]
    session = CliSession(build_initial_state(lab), "R1", scenario=lab)
    session.execute("enable")
    assert "Score: 0 / 100" in session.execute("submit")
    assert load_submits() == []


class TestTopics:
    def test_every_check_type_has_one(self) -> None:
        assert {*_TOPICS, "interface_mode"} == set(registered_types())

    @pytest.mark.parametrize(("mode", "topic"), [("trunk", "Trunks"), ("access", "Access ports")])
    def test_the_mode_decides_for_switchports(self, mode: str, topic: str) -> None:
        requirement = InterfaceModeRequirement(
            id="r", category="c", points=1, device="SW1", interface="gi0/1", mode=mode
        )
        assert topic_of(LABS["ccna-vlan-001"], requirement) == topic

    def test_troubleshooting_is_one_topic(self) -> None:
        lab = LABS[OTHER]
        assert {topic_of(lab, r) for r in lab.requirements} == {"Troubleshooting"}

    def test_now_uses_the_latest_submit_of_each_lab(self) -> None:
        def submit(lab: str, **points: int) -> Submit:
            checks = tuple(CheckRecord(topic, earned, 10) for topic, earned in points.items())
            when = datetime(2026, 1, 1, tzinfo=UTC)
            return Submit(lab, when, sum(points.values()), 10 * len(points), False, checks)

        topics = topic_progress([
            submit("a", Trunks=0, VLANs=10), submit("a", Trunks=10, VLANs=10),
            submit("b", Trunks=5),
        ])
        assert [(t.topic, t.percentage, t.missed, t.submits) for t in topics] == [
            ("Trunks", 75, 2, 3), ("VLANs", 100, 0, 2),
        ]


class TestProgressCommand:
    def test_overview(self) -> None:
        _solve()
        _run("save", OTHER)
        _run("assess", OTHER)
        lines = [" ".join(line.split()) for line in _run("progress").splitlines()]
        assert f"{LAB} 0% 100% 100% 3" in lines
        assert f"{OTHER} 15% 15% 15% 1" in lines
        topics = lines[lines.index("Topic Now Lost points in") + 1 :]
        assert topics[:2] == [
            "Troubleshooting 15% 1 of 1 submits", "Connectivity 100% 2 of 3 submits",
        ]

    def test_one_lab(self) -> None:
        _solve()
        lines = _run("progress", LAB).splitlines()
        assert [line.split("  ")[-1].strip() for line in lines if "UTC" in line] == [
            "IP addressing, Static routes, Connectivity",
            "IP addressing, Static routes, Connectivity",
            "nothing",
        ]

    def test_nothing_yet(self) -> None:
        assert "No submits yet." in _run("progress")
        assert f"No submits yet for {LAB}." in _run("progress", LAB)

    def test_unknown_lab(self) -> None:
        assert "not found" in _run("progress", "ccna-typo-001", code=1)

    def test_framed_in_a_terminal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _solve()
        monkeypatch.setattr(cli.panels, "enabled", lambda: True)
        output = _run("progress")
        assert "╭─ Labs" in output and "╭─ Topics, weakest first" in output
