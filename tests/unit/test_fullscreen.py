"""``netlab tui``: the same session engine and save file behind a full screen."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from textual import events
from textual.pilot import Pilot
from textual.widgets import Static
from typer.testing import CliRunner

from netlab.cli import app as cli
from netlab.cli.fullscreen import CommandInput, DevicePicker, LabApp, MapScreen
from netlab.core.errors import NetLabError
from netlab.grading import Assessment
from netlab.instructor import InstructorUnavailable
from netlab.persistence import has_session, load_session, save_session, session_lock
from netlab.scenarios import build_initial_state, load_scenario_file

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
LAB = "ccna-vlan-001"
Script = Callable[[Pilot], Awaitable[None]]


def _app(**options: object) -> LabApp:
    scenario = load_scenario_file(SCENARIOS_DIR / "vlan" / f"{LAB}.yaml")
    options.setdefault("save", lambda hostname: None)
    return LabApp(scenario, build_initial_state(scenario), "SW1", **options)  # type: ignore[arg-type]


def _drive(app: LabApp, script: Script, size: tuple[int, int] = (120, 40)) -> None:
    async def run() -> None:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await script(pilot)

    asyncio.run(run())


async def _type(pilot: Pilot, *commands: str) -> None:
    for command in commands:
        pilot.app.query_one(CommandInput).value = command
        await pilot.press("enter")
    await pilot.pause()


def _log(app: LabApp) -> str:
    return "\n".join(line.text.rstrip() for line in app.console_log.lines)


class TestObjectives:
    @pytest.mark.parametrize("size", [(120, 40), (80, 24)])
    def test_f4_shows_them_all_at_any_size(self, size: tuple[int, int]) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press("f4")
            await pilot.pause()
            shown = " ".join(_log(app).split())
            assert app.scenario.objectives
            assert all(objective in shown for objective in app.scenario.objectives)

        _drive(app, script, size)

    def test_f1_names_the_key(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press("f1")
            await pilot.pause()
            assert "F4 shows the objectives" in _log(app)

        _drive(app, script, (80, 24))


class TestConsole:
    def test_commands_change_the_network_and_echo(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press(*"enable", "enter")
            await _type(pilot, "conf t", "vlan 10", "bogus", "do show vlan brief")
            assert 10 in app.session.device.vlans  # type: ignore[attr-defined]
            assert "SW1> enable\nSW1# conf t\nSW1(config)# vlan 10" in _log(app)
            assert "% Invalid input detected at '^' marker.\n^" in _log(app)
            assert "VLAN0010" in _log(app)
            assert app.prompt_line == "SW1(config-vlan)# "

        _drive(app, script)

    def test_history(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "show vlan brief")
            field = app.query_one(CommandInput)
            await pilot.press(*"pin", "up")
            assert field.value == "show vlan brief"
            await pilot.press("up", "up")
            assert field.value == "enable"
            await pilot.press("down", "down")
            assert field.value == "pin"  # the unfinished line comes back

        _drive(app, script)

    def test_pasted_configuration_runs_line_by_line(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            field = app.query_one(CommandInput)
            field.post_message(events.Paste("enable\nconf t\n!\nvlan 10\n name ADMIN\nvlan 2"))
            await pilot.pause()
            assert app.session.device.vlans[10].name == "ADMIN"  # type: ignore[attr-defined]
            assert 2 not in app.session.device.vlans  # type: ignore[attr-defined]
            assert field.value == "vlan 2"  # not finished until Enter

        _drive(app, script)

    def test_report_is_shown_in_the_console(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "submit --hints")
            for text in ("─ To fix ", "PC-B has no IP address", "─ Score ", "0 / 100"):
                assert text in _log(app)

        _drive(app, script)

    def test_page_keys_scroll_the_console(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "submit")
            bottom = app.console_log.scroll_y
            assert bottom > 0
            await pilot.press("pageup")
            assert app.console_log.scroll_y < bottom
            await pilot.press("pagedown")
            assert app.console_log.scroll_y == bottom

        _drive(app, script, size=(120, 24))

    def test_brackets_are_not_markup(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "conf t", "interface gi0/1",
                        "description [red]x[/red]", "do show running-config")
            assert _log(app).count("description [red]x[/red]") == 2

        _drive(app, script)


class TestSidePanels:
    def test_network_follows_the_session(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            assert "▶ SW1" in app.network_text.plain
            assert "● Gi0/2 ─ PC-A Eth0" in app.network_text.plain
            await _type(pilot, "enable", "conf t", "interface gi0/2", "shutdown")
            assert "○ Gi0/2 ─ PC-A Eth0" in app.network_text.plain
            assert "○ Eth0 ─ SW1 Gi0/2" in app.network_text.plain
            await _type(pilot, "connect R1")
            assert "▶ R1" in app.network_text.plain
            assert "▶ SW1" not in app.network_text.plain

        _drive(app, script)

    def test_objectives_first_and_the_network_only_without_a_map(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            side, network = app.query_one("#side"), app.query_one("#network")
            assert side.children[0].id == "objectives"
            assert app.query_one("#map-pane").display
            assert not network.display
            await pilot.press("f7")  # hides the map
            assert network.display
            await pilot.press("f7")
            assert not network.display
            await pilot.resize_terminal(130, 16)  # too low for the map
            assert not app.query_one("#map-pane").display
            assert network.display

        _drive(app, script, size=(130, 40))

    @pytest.mark.parametrize(("width", "shown"), [(116, True), (115, False), (80, False)])
    def test_map_never_squeezes_the_console(self, width: int, shown: bool) -> None:
        """``show`` output is laid out for 80 columns."""
        app = _app()

        async def script(pilot: Pilot) -> None:
            side = app.query_one("#side")
            assert side.display is shown
            assert app.console_log.scrollable_content_region.width >= 79
            await pilot.press("f3")
            assert side.display is not shown
            assert app.query_one(CommandInput).has_focus

        _drive(app, script, size=(width, 30))

    def test_follows_resizes_until_the_student_chooses(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            side = app.query_one("#side")
            await pilot.resize_terminal(90, 30)
            assert not side.display
            await pilot.resize_terminal(130, 30)
            assert side.display
            await pilot.press("f3")
            await pilot.resize_terminal(140, 30)
            assert not side.display

        _drive(app, script)


class TestSavingAndLeaving:
    def test_saves_after_accepted_commands_only(self) -> None:
        saved: list[str] = []
        app = _app(save=saved.append)

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "bogus", "", "! note", "connect R1")
            assert saved == ["SW1", "R1"]

        _drive(app, script)

    def test_failed_save_is_reported_once(self) -> None:
        def fail(hostname: str) -> None:
            raise NetLabError("disk full")

        app = _app(save=fail)

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "disable")
            assert _log(app).count("progress is not on disk: disk full") == 1

        _drive(app, script)

    @pytest.mark.parametrize("keys", [["ctrl+d"], ["ctrl+c"], ["ctrl+q"], [*"exit", "enter"]])
    def test_ways_out(self, keys: list[str]) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press(*keys)
            await pilot.pause()
            assert not app.is_running

        _drive(app, script)

    def test_ctrl_c_only_clears_an_unfinished_line(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press(*"conf", "ctrl+c")
            assert app.query_one(CommandInput).value == ""
            assert app.is_running

        _drive(app, script)

    def test_notice_is_visible(self) -> None:
        app = _app(notice="this lab has changed")

        async def script(pilot: Pilot) -> None:
            assert "this lab has changed" in _log(app)

        _drive(app, script)


class TestCommand:
    @pytest.fixture()
    def opened(self, monkeypatch: pytest.MonkeyPatch) -> list[LabApp]:
        """Runs the command without drawing; the app types ``enable``."""
        apps: list[LabApp] = []

        def run(self: LabApp) -> None:
            apps.append(self)
            self.session.execute("enable")
            with pytest.raises(NetLabError), session_lock(LAB):
                pass

        monkeypatch.setattr(LabApp, "run", run)
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)
        return apps

    @staticmethod
    def _tui(*args: str, code: int = 0) -> str:
        result = CliRunner().invoke(
            cli.app, ["tui", *args, "--scenarios-dir", str(SCENARIOS_DIR)]
        )
        assert result.exit_code == code, result.output
        return result.output

    def test_starts_saves_and_says_farewell(self, opened: list[LabApp]) -> None:
        assert "progress saved" in self._tui(LAB, "--device", "R1")
        assert opened[0].session.device.node_id == "R1"
        snapshot, _state = load_session(LAB)
        assert snapshot.hostname == "R1"
        assert snapshot.scenario_version == 3

    def test_continues_saved_progress(self, opened: list[LabApp]) -> None:
        state = build_initial_state(load_scenario_file(SCENARIOS_DIR / "vlan" / f"{LAB}.yaml"))
        state.device("SW1").create_vlan(10)  # type: ignore[attr-defined]
        save_session(LAB, "PC-A", state, 2)
        self._tui(LAB)
        assert opened[0].session.device.node_id == "PC-A"
        snapshot, restored = load_session(LAB)
        assert 10 in restored.device("SW1").vlans  # type: ignore[attr-defined]
        assert snapshot.scenario_version == 2
        assert "has changed since you started it" in (opened[0].notice or "")

    def test_needs_a_terminal(self) -> None:
        assert f"netlab start {LAB}" in self._tui(LAB, code=1)
        assert not has_session(LAB)

    def test_crash_keeps_progress_and_fails(
        self, opened: list[LabApp], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(LabApp, "return_code", 1)
        self._tui(LAB, code=1)
        assert has_session(LAB)


def test_other_commands_do_not_load_textual() -> None:
    code = "import sys, netlab.cli.app; sys.exit('textual' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def _text(app: LabApp, selector: str) -> str:
    return str(app.query_one(selector, Static).render())


class TestFunctionKeys:
    def test_help_keeps_the_unfinished_line(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press(*"ena", "f1")
            await pilot.pause()
            assert "Enter privileged EXEC" in _log(app)
            assert app.query_one(CommandInput).value == "ena"

        _drive(app, script)

    def test_pick_a_device(self) -> None:
        saved: list[str] = []
        app = _app(save=saved.append)

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "conf t", "hostname CORE")
            await pilot.press("f2")
            await pilot.pause()
            await pilot.press("down", "enter")  # starts on SW1, the second device
            await pilot.pause()
            assert app.session.device.node_id == "PC-A"
            assert "Connected to PC-A." in _log(app)
            assert saved[-1] == "PC-A"
            assert app.query_one(CommandInput).has_focus
            await _type(pilot, "connect SW1")
            assert app.prompt_line == "CORE(config)# "

        _drive(app, script)

    @pytest.mark.parametrize("key", ["escape", "f2"])
    def test_leave_the_picker(self, key: str) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press("f2")
            await pilot.pause()
            # Neither another function key nor a resize may disturb the picker.
            await pilot.press("f1", "f3", "f5")
            await pilot.resize_terminal(80, 24)
            assert isinstance(app.screen, DevicePicker)
            await pilot.press(key)
            await pilot.pause()
            assert not isinstance(app.screen, DevicePicker)
            assert app.session.device.node_id == "SW1"
            assert _log(app) == ""
            assert not app.query_one("#side").display
            assert app.query_one(CommandInput).has_focus

        _drive(app, script)

    @pytest.mark.parametrize("commands", [[], ["enable", "conf t", "interface gi0/1"]])
    def test_submit_in_any_mode_without_leaving_it(self, commands: list[str]) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, *commands)
            before = app.prompt_line
            await pilot.press("f5")
            await pilot.pause()
            assert "─ Score " in _log(app)
            assert "PC-B has no IP address" not in _log(app)
            await pilot.press("f6")
            await pilot.pause()
            assert "PC-B has no IP address" in _log(app)
            assert app.prompt_line == before

        _drive(app, script)

    def test_every_key_is_listed_at_80_columns(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            rows = app.screen._compositor.render_strips()
            footer = "".join(segment.text for segment in rows[-1])
            for label in ("f1 Help", "f2 Devices", "f3 Panels", "f5 Submit", "f6 Hints",
                          "Scroll", "Quit"):
                assert label in footer

        _drive(app, script, size=(80, 24))


class TestLastResult:
    @pytest.mark.parametrize("how", ["f5", "submit"])
    def test_only_changes_when_submitting(self, how: str) -> None:
        """Live marks would tell students what is right before they submit."""
        app = _app()

        async def submit(pilot: Pilot) -> None:
            if how == "f5":
                await pilot.press("f5")
                await pilot.pause()
            else:
                await _type(pilot, "do submit")

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "conf t", "vlan 10", "name ADMIN")
            assert not app.query_one("#result").display
            assert _text(app, "#score") == ""
            await submit(pilot)
            assert app.query_one("#result").display
            assert "Last submit 15 / 100" in _text(app, "#score")
            assert "~ VLAN Configuration 15/20" in _text(app, "#result")
            assert "✗ Connectivity" in _text(app, "#result")
            await _type(pilot, "vlan 20")
            assert "15 / 100" in _text(app, "#score")
            await submit(pilot)
            assert "20 / 100" in _text(app, "#score")
            assert "✓ VLAN Configuration 20/20" in _text(app, "#result")

        _drive(app, script)


class TestInstructor:
    def test_needs_a_submit_first(self) -> None:
        def never(scenario: object, assessment: object) -> str:
            raise AssertionError("asked")

        app = _app(explain=never)

        async def script(pilot: Pilot) -> None:
            await pilot.press("f8")
            await pilot.pause()
            assert "Submit first with F5" in _log(app)

        _drive(app, script)

    def test_explains_the_last_submit_and_keeps_the_console(self) -> None:
        asked: list[int] = []

        def explain(scenario: object, assessment: Assessment) -> str:
            asked.append(assessment.earned_points)
            return "VLAN 10 needs the name ADMIN."

        app = _app(explain=explain)

        async def script(pilot: Pilot) -> None:
            await _type(pilot, "enable", "conf t", "vlan 10")
            await pilot.press("f5")
            await _type(pilot, "name ADMIN")  # after the submit: not part of it
            await pilot.press("f8")
            await app.workers.wait_for_complete()
            await pilot.pause()
            log = _log(app)
            assert "Asking the instructor" in log
            assert "Instructor\nVLAN 10 needs the name ADMIN." in log
            assert "Why is written by the local model and can be wrong" in " ".join(log.split())
            assert asked == [app._submitted.earned_points]
            assert app.prompt_line == "SW1(config-vlan)# "
            assert app.query_one(CommandInput).has_focus

        _drive(app, script)

    def test_unavailable_is_shown_without_ending_the_lab(self) -> None:
        def explain(scenario: object, assessment: object) -> str:
            raise InstructorUnavailable("No answer from Ollama. Start it with: ollama serve")

        app = _app(explain=explain)

        async def script(pilot: Pilot) -> None:
            await pilot.press("f5", "f8")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "The instructor is not available" in _log(app)
            assert "ollama serve" in _log(app)
            assert app.is_running
            await pilot.press("f8")  # it may be asked again
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert _log(app).count("ollama serve") == 2

        _drive(app, script)

    def test_named_by_help_and_the_result_panel(self) -> None:
        app = _app(explain=lambda scenario, assessment: "")

        async def script(pilot: Pilot) -> None:
            await pilot.press("f1", "f5")
            await pilot.pause()
            assert "F8 asks the instructor" in " ".join(_log(app).split())
            assert app.query_one("#result").border_subtitle == "F8 explains"

        _drive(app, script)


class TestMap:
    def test_it_is_above_the_console_and_follows_the_commands(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            drawing = app.query_one("#live-map", Static)
            before = str(drawing.render())
            assert "▶ SW1" in before and "Gi0/2" in before
            assert before.count("○") == 0
            await _type(pilot, "enable", "configure terminal", "interface gi0/2", "shutdown")
            assert str(drawing.render()).count("○") == 2
            await _type(pilot, "end", "connect R1")
            assert "▶ R1" in str(drawing.render())
            assert app.query_one("#map-pane").region.bottom <= app.console_log.region.y

        _drive(app, script)

    @pytest.mark.parametrize("size", [(120, 40), (80, 24)])
    def test_the_command_line_follows_the_output(self, size: tuple[int, int]) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            log, line, frame = app.console_log, app.query_one("#line"), app.query_one("#console")

            def in_place() -> bool:
                at_end = log.scroll_y == log.max_scroll_y
                below = line.region.y == log.region.bottom
                return at_end and below and line.region.bottom <= frame.content_region.bottom

            await _type(pilot, "enable")
            first = line.region.y
            assert in_place()
            await _type(pilot, "show vlan brief")
            assert line.region.y > first
            assert in_place()
            await _type(pilot, *["show running-config"] * 4)
            assert log.max_scroll_y > 0
            assert in_place()
            for _ in range(2):
                await pilot.press("f7")
                await pilot.pause()
                assert in_place()
            await pilot.resize_terminal(120, 30)
            await pilot.pause()
            assert in_place()

        _drive(app, script, size)

    def test_f7_hides_it_and_brings_it_back(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            pane = app.query_one("#map-pane")
            assert pane.display
            await pilot.press("f7")
            assert not pane.display
            await _type(pilot, "enable")  # drawing it again does not bring it back
            assert not pane.display
            await pilot.press("f7")
            assert pane.display

        _drive(app, script)

    @pytest.mark.parametrize("key", ["escape", "f7"])
    def test_without_room_it_gets_its_own_screen(self, key: str) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            assert not app.query_one("#map-pane").display
            await pilot.press("f7")
            await pilot.pause()
            assert isinstance(app.screen, MapScreen)
            # Neither another function key nor a resize may disturb the map.
            await pilot.press("f2")
            await pilot.resize_terminal(90, 22)
            await pilot.pause()
            assert isinstance(app.screen, MapScreen)
            assert "▶ SW1" in str(app.screen.query_one("#map", Static).render())
            await pilot.press(key)
            await pilot.pause()
            assert len(app.screen_stack) == 1
            assert app.query_one(CommandInput).has_focus

        _drive(app, script, (80, 24))


class TestPingOnTheMap:
    """``run_command`` is called directly: the pilot waits until nothing moves."""

    ADDRESSES = (
        "connect PC-B", "ip address 10.0.0.2 255.255.255.0",
        "connect PC-A", "ip address 10.0.0.1 255.255.255.0",
    )

    def test_there_and_back(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, *self.ADDRESSES)
            drawing = app.query_one("#live-map", Static)
            before = str(drawing.render())
            app.run_command("ping 10.0.0.2")
            colours: list[str] = []
            while app._ping_timer is not None:
                styles = {str(span.style) for span in drawing.render().spans}  # type: ignore[union-attr]
                joined = " ".join(styles)
                colours += [c for c in ("yellow", "cyan") if f"bright_{c}" in joined]
                await asyncio.sleep(0.01)
            assert list(dict.fromkeys(colours)) == ["yellow", "cyan"]  # the request first
            assert "✓" in str(drawing.render())
            assert app.query_one("#map-pane").border_subtitle == "10.0.0.2: answered"
            await _type(pilot, "ipconfig")  # the next command clears it
            assert str(drawing.render()) == before

        _drive(app, script)

    @pytest.mark.parametrize("level", ["full", "none"])
    def test_lost(self, level: str) -> None:
        app = _app()
        app.animation_level = level  # type: ignore[assignment]

        async def script(pilot: Pilot) -> None:
            await _type(pilot, *self.ADDRESSES, "ping 10.0.0.9")
            drawing = str(app.query_one("#live-map", Static).render())
            assert "✗" in drawing.splitlines()[-4]  # on the box of PC-A
            assert app.query_one("#map-pane").border_subtitle == "10.0.0.9: lost at PC-A"

        _drive(app, script)

    def test_the_next_command_or_hiding_the_map_stops_it(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await _type(pilot, *self.ADDRESSES)
            for interrupt in (
                lambda: app.run_command("ipconfig"), app.action_show_map,
            ):
                app.run_command("ping 10.0.0.2")
                assert app._ping_timer is not None
                interrupt()
                assert app._ping_timer is None
            app.run_command("ping 10.0.0.2")  # the map is hidden
            assert app._ping_timer is None
            await pilot.pause()

        _drive(app, script)
