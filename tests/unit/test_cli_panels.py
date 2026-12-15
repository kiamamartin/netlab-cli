"""The framed look: only on a terminal with room for it, never when piped."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from rich.console import Console
from rich.text import Text
from typer.testing import CliRunner

from netlab.cli import ui
from netlab.cli.app import app

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
SOURCE = SCENARIOS_DIR / "vlan" / "ccna-vlan-001.yaml"
LAB = "ccna-vlan-001"


def _terminal(monkeypatch: pytest.MonkeyPatch, width: int = 80) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(ui, "out", Console(force_terminal=True, width=width))


def _run(*args: str, directory: Path = SCENARIOS_DIR, input: str = "", code: int = 0) -> str:
    result = CliRunner().invoke(app, [*args, "--scenarios-dir", str(directory)], input=input)
    assert result.exit_code == code, result.output
    return Text.from_ansi(result.output).plain


def _row(output: str, lab: str) -> str:
    return next(line for line in output.splitlines() if lab in line)


class TestLabList:
    def test_one_row_per_lab(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _terminal(monkeypatch)
        output = _run("list")
        assert output.startswith("╭─ NetLab ")
        for text in ("Department VLAN Deployment", "beginner", "20m", "–"):
            assert text in _row(output, LAB)
        assert len(output.splitlines()) < 12
        assert {len(line) for line in output.splitlines()} == {80}

    def test_shows_the_saved_score(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _run("start", LAB, "--device", "SW1", input="enable\nconf t\nvlan 10\nvlan 20\n")
        _terminal(monkeypatch)
        assert "15%" in _row(_run("list"), LAB)

    def test_unreadable_save_does_not_break_the_list(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from netlab.persistence import session_path

        _run("save", LAB, "--device", "SW1")
        session_path(LAB).write_text("{not json", encoding="utf-8")
        _terminal(monkeypatch)
        assert "unreadable" in _row(_run("list"), LAB)

    def test_diagrams_on_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _terminal(monkeypatch)
        assert "Links:" not in _run("list")
        assert "Links:" not in _run("list", "--no-diagram")
        assert _run("list", "--diagram").count("Links:") == 3

    def test_broken_lab_is_still_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "good.yaml").write_text(SOURCE.read_text(encoding="utf-8"))
        (tmp_path / "bad.yaml").write_text("id: [unclosed\n", encoding="utf-8")
        _terminal(monkeypatch)
        output = _run("list", directory=tmp_path, code=1)
        assert LAB in output
        assert "bad.yaml" in output

    def test_long_or_bracketed_titles_survive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        data = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
        data["title"] = "[red]Routing[/red] " + "between very many departments " * 3
        (tmp_path / "lab.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        _terminal(monkeypatch)
        output = _run("list", directory=tmp_path)
        assert "[red]Routing[/red]" in output
        assert output.count("departments") == 3
        assert LAB in output
        assert {len(line) for line in output.splitlines()} == {80}


class TestStartScreen:
    def test_frames_network_and_objectives(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _terminal(monkeypatch)
        output = _run("start", LAB, "--device", "SW1")
        screen = output[: output.index("Connecting to SW1")]
        for text in (
            f"╭─ {LAB} ", "Department VLAN Deployment", "beginner", "20 min", "SW1 Gi0/2 ↔ PC-A",
            "╭─ Objectives ", "Create VLAN 10", "verify it with ping", "connect",
        ):
            assert text in screen
        assert max(len(line) for line in screen.splitlines()) <= 80
        assert "Session ended — progress saved." in output

    def test_resume_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _run("save", LAB, "--device", "SW1")
        _terminal(monkeypatch)
        assert "resumed" in _run("resume", LAB)

    def test_lab_without_objectives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        data = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
        del data["objectives"]
        (tmp_path / "lab.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        _terminal(monkeypatch)
        assert "Objectives" not in _run("start", LAB, "--device", "SW1", directory=tmp_path)


@pytest.mark.parametrize("command", [("list",), ("start", LAB, "--device", "SW1", "--fresh")])
def test_plain_text_when_piped_narrow_or_dumb(
    monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    piped = _run(*command)
    assert "╭" not in piped
    _terminal(monkeypatch, width=79)
    assert "╭" not in _run(*command)
    _terminal(monkeypatch)
    monkeypatch.setenv("TERM", "dumb")
    assert "╭" not in _run(*command)
