"""UI contract tests: the Argenta-inspired presentation layer.

Companion to ``test_cli.py`` (which pins command *content*): these tests pin
*how* output is presented — the guarantees :mod:`netlab.cli.ui` makes to
every command handler and to whatever pipes the CLI:

- dividing lines (static and content-fitted) structure the output;
- system messages: one ``Error:`` prefix, warnings/errors on stderr,
  content on stdout;
- verbatim rendering — rich never re-wraps lines, never swallows bracketed
  tags, and never emits ANSI escapes into a non-TTY stream;
- sessions open with a framed welcome and close with a farewell that names
  the resume command;
- domain errors render as one clean ``Error:`` line, never a traceback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from netlab.cli import ui
from netlab.cli.app import app

runner = CliRunner()

PROJECT_ROOT = Path(__file__).parents[2]
SCENARIOS_DIR = PROJECT_ROOT / "scenarios"


def _dividers(text: str) -> list[str]:
    """Lines composed entirely of dividing-line characters."""
    return [line for line in text.splitlines() if line and set(line) == {"─"}]


class TestUiPrimitives:
    """The printer's contract, asserted through capsys (non-TTY capture)."""

    def test_line_is_verbatim_markup_off(self, capsys: pytest.CaptureFixture[str]) -> None:
        ui.line("devices: [beginner]  keep  spacing")
        out = capsys.readouterr().out
        # Bracketed tags survive literally (markup is disabled) and runs of
        # spaces are untouched.
        assert out == "devices: [beginner]  keep  spacing\n"

    def test_line_never_emits_ansi(self, capsys: pytest.CaptureFixture[str]) -> None:
        ui.line("styled?", style="bold red")
        captured = capsys.readouterr()
        assert "\x1b[" not in captured.out

    def test_rule_is_static_and_capped(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("COLUMNS", raising=False)
        ui.rule()
        rendered = capsys.readouterr().out.rstrip("\n")
        assert set(rendered) == {ui.RULE_CHARACTER}
        assert len(rendered) == ui.MAX_RULE_WIDTH

    def test_fit_rule_sizes_to_longest_sample(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ui.fit_rule("short", "x" * 40)
        assert capsys.readouterr().out == ui.RULE_CHARACTER * 40 + "\n"

    def test_fit_rule_respects_minimum(self, capsys: pytest.CaptureFixture[str]) -> None:
        ui.fit_rule("hi")
        rendered = capsys.readouterr().out.rstrip("\n")
        assert len(rendered) == ui.MIN_RULE_WIDTH

    def test_header_is_title_plus_rule(self, capsys: pytest.CaptureFixture[str]) -> None:
        ui.header("NetLab scenarios")
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == "NetLab scenarios"
        assert set(lines[1]) == {ui.RULE_CHARACTER}

    def test_error_is_prefixed_and_on_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ui.error("scenario missing")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == "Error: scenario missing\n"
        assert "\x1b[" not in captured.err

    def test_warning_is_on_stderr(self, capsys: pytest.CaptureFixture[str]) -> None:
        ui.warning("connecting to SW1 by default")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "connecting to SW1" in captured.err

    def test_hint_renders_label_colon_value(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ui.hint("Resume with", "netlab resume x")
        assert capsys.readouterr().out == "Resume with: netlab resume x\n"

    def test_fail_raises_exit_1_after_rendering(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(typer.Exit) as excinfo:
            ui.fail("boom")
        assert excinfo.value.exit_code == 1
        assert "Error: boom" in capsys.readouterr().err

    def test_banner_framed_by_matching_dividers(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ui.banner("Title", "detail")
        lines = capsys.readouterr().out.splitlines()
        assert set(lines[0]) == {ui.RULE_CHARACTER}
        assert lines[0] == lines[-1]
        assert "Title" in lines
        assert "detail" in lines


class TestListPresentation:
    def test_header_divides_and_separates_entries(self) -> None:
        result = runner.invoke(app, ["list", "--scenarios-dir", str(SCENARIOS_DIR)])
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        assert lines[0] == "NetLab scenarios"
        # Header rule + one separator per additional entry (three scenarios).
        assert len(_dividers(result.output)) >= 3

    def test_metadata_labels_are_column_aligned(self) -> None:
        result = runner.invoke(app, ["list", "--scenarios-dir", str(SCENARIOS_DIR)])
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        devices_row = next(line for line in lines if "devices:" in line)
        estimated_row = next(line for line in lines if "estimated:" in line)
        devices_value = devices_row.split("devices:", 1)[1].lstrip()
        estimated_value = estimated_row.split("estimated:", 1)[1].lstrip()
        # Values start in the same column regardless of label length.
        assert devices_row.index(devices_value) == estimated_row.index(estimated_value)

    def test_captured_output_carries_no_ansi(self) -> None:
        result = runner.invoke(app, ["list", "--scenarios-dir", str(SCENARIOS_DIR)])
        assert "\x1b[" not in result.output

    def test_difficulty_tag_survives_verbatim(self) -> None:
        result = runner.invoke(app, ["list", "--scenarios-dir", str(SCENARIOS_DIR)])
        assert "[beginner]" in result.output
        assert "[intermediate]" in result.output


class TestCleanErrors:
    """The _guard/``ui.fail`` path: one message line, no traceback."""

    def test_unknown_scenario_is_a_clean_error(self) -> None:
        result = runner.invoke(
            app,
            ["devices", "--scenario-id", "no-such-lab", "--scenarios-dir", str(SCENARIOS_DIR)],
        )
        assert result.exit_code == 1
        assert "Error: scenario 'no-such-lab' not found" in result.output
        assert "Traceback" not in result.output
        assert "ScenarioError" not in result.output

    def test_missing_session_error_is_prefixed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        result = runner.invoke(
            app, ["assess", "ccna-vlan-001", "--scenarios-dir", str(SCENARIOS_DIR)]
        )
        assert result.exit_code == 1
        assert "Error: no saved session" in result.output
        assert "Traceback" not in result.output


class TestSessionFraming:
    def test_start_frames_session_and_says_farewell(self) -> None:
        result = runner.invoke(
            app,
            [
                "start", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="exit\n",
        )
        assert result.exit_code == 0, result.output
        out = result.output
        assert "Starting scenario ccna-vlan-001 — Department VLAN Deployment" in out
        assert "Objectives:" in out
        assert "Tip: type 'help'" in out
        # Welcome block is framed by dividing lines.
        assert len(_dividers(out)) >= 2
        # Farewell confirms the save and points at the persistence command.
        assert "Session ended — progress saved." in out
        assert "Resume with: netlab resume ccna-vlan-001" in out
        # The session states how to terminate — and that terminating saves.
        assert "Quit: 'exit' at the SW1> prompt" in out
        assert "Save: automatic when the session ends" in out

    def test_pipe_exit_still_ends_session(self) -> None:
        # EOF (no exit command) terminates too; the farewell still renders.
        result = runner.invoke(
            app,
            [
                "console", "--scenario", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="",
        )
        assert result.exit_code == 0, result.output
        assert "Session ended — progress saved." in result.output


class TestErrorVocabulary:
    """One vocabulary for the same class of error, everywhere."""

    def test_switch_only_show_on_router_uses_canonical_marker(self) -> None:
        result = runner.invoke(
            app,
            [
                "console", "--scenario", "ccna-vlan-001", "--device", "R1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="enable\nshow vlan brief\nexit\n",
        )
        assert result.exit_code == 0, result.output
        assert "% Invalid input detected at '^' marker." in result.output
        # The bespoke '...' format is gone.
        assert "on R1" not in result.output

    def test_bare_show_renders_incomplete(self) -> None:
        result = runner.invoke(
            app,
            [
                "console", "--scenario", "ccna-vlan-001", "--device", "SW1",
                "--scenarios-dir", str(SCENARIOS_DIR),
            ],
            input="show\nexit\n",
        )
        assert result.exit_code == 0, result.output
        assert "% Incomplete command." in result.output
