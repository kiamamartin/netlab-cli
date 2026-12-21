"""The start screen of ``netlab tui``, and the way into a lab and back."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from rich.text import Text
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import OptionList
from typer.testing import CliRunner

from netlab.cli import app as cli
from netlab.cli.fullscreen import LabApp
from netlab.cli.startscreen import (
    LEARNING_ORDER,
    LOGO,
    SMALL_LOGO,
    TAGLINE,
    StartApp,
    cable_text,
    logo_text,
)
from netlab.persistence import has_session, load_session, session_lock, session_path
from netlab.scenarios import discover_scenarios

ROOT = Path(__file__).parents[2]
SCENARIOS_DIR = ROOT / "scenarios"
LABS = [scenario for _path, scenario in discover_scenarios(SCENARIOS_DIR)[0]]
Script = Callable[[Pilot], Awaitable[None]]


def _app(scores: dict[str, int | str] | None = None, **options: object) -> StartApp:
    return StartApp([(lab, (scores or {}).get(lab.id)) for lab in LABS], **options)  # type: ignore[arg-type]


def _drive(app: StartApp, script: Script, size: tuple[int, int] = (120, 40)) -> None:
    async def run() -> None:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await script(pilot)

    asyncio.run(run())


def _screen(app: StartApp) -> str:
    """What is drawn, one line per row."""
    width = app.size.width
    strips = app.screen._compositor.render_strips(app.size)
    return "\n".join(strip.text[:width] for strip in strips)


class TestScreen:
    def test_the_order_is_the_one_in_the_readme(self) -> None:
        rows = re.findall(r"^\| `(ccna-[\w-]+)`", (ROOT / "README.md").read_text(), re.M)
        assert tuple(rows) == LEARNING_ORDER
        assert [lab.id for lab, _score in _app().labs] == rows

    def test_labs_of_ones_own_come_last(self) -> None:
        own = LABS[0].model_copy(update={"id": "aaa-001"})
        app = StartApp([(own, None), *((lab, None) for lab in LABS)])
        assert app.labs[-1][0].id == "aaa-001"

    def test_a_small_window_scrolls_to_the_last_lab(self) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            assert LEARNING_ORDER[0] in _screen(app)
            await pilot.press("end")
            await pilot.pause()
            assert LEARNING_ORDER[-1] in _screen(app)

        _drive(app, script, (80, 24))

    # Just high enough for every lab: the roomy layout spends 13 rows on the logo and frame.
    @pytest.mark.parametrize("size", [(120, max(40, len(LABS) + 13)), (80, len(LABS) + 8)])
    def test_every_lab_with_its_score(self, size: tuple[int, int]) -> None:
        app = _app({"ccna-vlan-001": 100, "ccna-acl-001": "unreadable"})

        async def script(pilot: Pilot) -> None:
            shown = _screen(app)
            rows = {lab.id: next(r for r in shown.splitlines() if lab.id in r) for lab in LABS}
            assert "100%" in rows["ccna-vlan-001"]
            assert "unreadable" in rows["ccna-acl-001"]
            assert "Connect Two Offices" in rows["ccna-route-001"]
            assert "intermediate" in rows["ccna-route-001"]
            assert "–" in rows["ccna-route-001"]
            assert "1 complete  1 started" in shown
            assert f"{len(LABS) - 2} to go" in shown
            assert "Enter continues" in shown
            assert (LOGO if size[0] >= 100 else SMALL_LOGO)[0].strip() in shown
            assert TAGLINE in shown

        _drive(app, script, size)

    def test_details_follow_the_cursor(self) -> None:
        app = _app(selected="ccna-acl-001")

        async def script(pilot: Pilot) -> None:
            assert "Guests may open the web page" in _screen(app)
            await pilot.press("down")
            await pilot.pause()
            shown = _screen(app)
            assert "Guests may open the web page" not in shown
            assert "PC-A, PC-B, PC-C" in shown
            assert "Enter starts" in shown
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            assert not app.query_one("#details").display

        _drive(app, script)

    def test_starts_at_the_top_if_the_last_lab_is_gone(self) -> None:
        app = _app(selected="deleted-001")

        async def script(pilot: Pilot) -> None:
            assert app.query_one("#labs", OptionList).highlighted == 0
            await pilot.press("enter")
            await pilot.pause()

        _drive(app, script)
        assert app.return_value == "ccna-vlan-001"

    @pytest.mark.parametrize("key", ["q", "ctrl+q", "ctrl+c"])
    def test_quitting(self, key: str) -> None:
        app = _app()

        async def script(pilot: Pilot) -> None:
            await pilot.press(key)
            await pilot.pause()
            assert not app.is_running

        _drive(app, script)
        assert app.return_value is None

    def test_notice(self) -> None:
        app = _app(notice=Text("something to know"))

        async def script(pilot: Pilot) -> None:
            assert "something to know" in _screen(app)

        _drive(app, script)


class TestBranding:
    @pytest.mark.parametrize("logo", [LOGO, SMALL_LOGO])
    def test_logo_is_a_rectangle(self, logo: tuple[str, ...]) -> None:
        assert len({len(line) for line in logo}) == 1
        for lit in (0, 10, None):  # lighting up changes colours only
            assert logo_text(logo, lit).plain == "\n".join(logo)

    @pytest.mark.parametrize("width", [0, 40, 76, 116, 200])
    def test_the_packet_moves_without_moving_the_cable(self, width: int) -> None:
        still = cable_text(width).plain
        assert len(still) == max(width, 24)
        for packet in range(width + 5):
            moving = cable_text(width, packet).plain
            assert moving.replace("●", "─") == still
        assert "●" not in still

    @pytest.mark.parametrize("size", [(99, 40), (69, 40), (40, 15), (10, 5), (3, 2)])
    def test_small_windows(self, size: tuple[int, int]) -> None:
        app = _app(intro=True)

        async def script(pilot: Pilot) -> None:
            await pilot.resize_terminal(*size)
            await pilot.press("down", "down")
            await asyncio.sleep(0.2)
            assert app.query_one("#logo").size.height <= len(SMALL_LOGO)
            assert app.query_one("#hero").size.height <= 3
            await pilot.resize_terminal(120, 40)  # and large again
            await pilot.pause()
            assert app.query_one("#logo").size.height == len(LOGO)
            await pilot.press("enter")
            await pilot.pause()

        _drive(app, script)
        assert app.return_value == LEARNING_ORDER[2]

    def test_everything_comes_to_rest(self) -> None:
        app = _app(intro=True)

        async def script(pilot: Pilot) -> None:
            assert app._logo_timer is not None
            await pilot.press("down")
            for _ in range(200):
                await asyncio.sleep(0.05)
                if app._packet is None and app._lit >= len(LOGO[0]):
                    break
            assert app._packet is None
            assert app._lit >= len(LOGO[0])
            assert "●" not in _screen(app)

        _drive(app, script)

    @pytest.mark.parametrize("tick", ["_light_up", "_move_packet"])
    def test_a_tick_while_closing(self, monkeypatch: pytest.MonkeyPatch, tick: str) -> None:
        """Timers outlive the widgets for a moment when the screen closes."""
        prune = StartApp._prune
        late: list[str] = []

        async def then_tick(app: StartApp, *nodes: Widget, **options: object) -> None:
            await prune(app, *nodes, **options)  # type: ignore[arg-type]
            if not app.is_running:
                app._lit = app._packet = 0
                getattr(app, tick)()
                late.append(tick)

        monkeypatch.setattr(StartApp, "_prune", then_tick)

        async def script(pilot: Pilot) -> None:
            assert not late

        _drive(_app(), script)
        assert late

    def test_a_tick_after_the_packet_has_arrived(self) -> None:
        """Stopping a timer does not take back a tick that is already waiting."""
        app = _app()

        async def script(pilot: Pilot) -> None:
            app._send_packet()
            while app._packet is not None:
                app._move_packet()
            app._move_packet()
            assert app._packet is None

        _drive(app, script)

    def test_animations_can_be_switched_off(self) -> None:
        app = _app()
        app.animation_level = "none"

        async def script(pilot: Pilot) -> None:
            await pilot.press("down")
            assert app._packet is None

        _drive(app, script)


class TestCommand:
    @pytest.fixture()
    def shown(self, monkeypatch: pytest.MonkeyPatch) -> list[StartApp]:
        """Runs without drawing. ``choices`` are the labs opened in turn."""
        screens: list[StartApp] = []

        def start(self: StartApp) -> str | None:
            screens.append(self)
            return self.choices.pop(0) if self.choices else None  # type: ignore[attr-defined]

        monkeypatch.setattr(StartApp, "run", start)
        monkeypatch.setattr(StartApp, "choices", [], raising=False)
        monkeypatch.setattr(LabApp, "run", lambda self: self.session.execute("enable"))
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)
        return screens

    @staticmethod
    def _tui(*args: str, directory: Path = SCENARIOS_DIR, code: int = 0) -> str:
        result = CliRunner().invoke(cli.app, ["tui", *args, "--scenarios-dir", str(directory)])
        assert result.exit_code == code, result.output
        return result.output

    def test_into_a_lab_and_back(self, shown: list[StartApp]) -> None:
        StartApp.choices = ["ccna-nat-001"]  # type: ignore[attr-defined]
        assert self._tui() == ""
        first, second = shown
        assert first._selected is None and first._notice is None
        assert first._lit == 0  # the logo lights up once, not on every return
        assert second._lit == len(LOGO[0])
        assert second._selected == "ccna-nat-001"
        assert "ccna-nat-001 is saved" in str(second._notice)
        assert {lab.id: score for lab, score in second.labs}["ccna-nat-001"] == 10
        assert load_session("ccna-nat-001")[0].hostname == "R1"

    def test_the_next_visit_starts_at_the_last_lab(self, shown: list[StartApp]) -> None:
        StartApp.choices = ["ccna-nat-001", "ccna-acl-001"]  # type: ignore[attr-defined]
        self._tui()
        self._tui()
        assert shown[-1]._selected == "ccna-acl-001"

    def test_a_lab_that_cannot_open_leads_back(self, shown: list[StartApp]) -> None:
        StartApp.choices = ["ccna-nat-001", "ccna-acl-001"]  # type: ignore[attr-defined]
        session_path("ccna-acl-001").parent.mkdir(parents=True, exist_ok=True)
        session_path("ccna-acl-001").write_text("{broken")
        with session_lock("ccna-nat-001"):
            self._tui()
        assert "open in another terminal" in str(shown[1]._notice)
        assert "ccna-acl-001" in str(shown[2]._notice)
        assert not has_session("ccna-nat-001")
        assert session_path("ccna-acl-001").read_text() == "{broken"

    def test_a_crash_is_not_hidden(
        self, shown: list[StartApp], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        StartApp.choices = ["ccna-nat-001"]  # type: ignore[attr-defined]
        monkeypatch.setattr(LabApp, "return_code", 1)
        self._tui(code=1)
        assert len(shown) == 1
        assert has_session("ccna-nat-001")

    def test_broken_lab_files_are_mentioned(self, shown: list[StartApp], tmp_path: Path) -> None:
        good = SCENARIOS_DIR / "vlan" / "ccna-vlan-001.yaml"
        (tmp_path / "good.yaml").write_text(good.read_text())
        (tmp_path / "bad.yaml").write_text("id: [")
        self._tui(directory=tmp_path)
        assert "1 lab file(s) could not be read" in str(shown[0]._notice)

    def test_no_labs(self, shown: list[StartApp], tmp_path: Path) -> None:
        assert "no labs found" in self._tui(directory=tmp_path, code=1)

    def test_device_needs_a_lab(self, shown: list[StartApp]) -> None:
        assert "needs a lab" in self._tui("--device", "R1", code=2)

    def test_without_a_terminal_a_lab_is_still_required(self) -> None:
        assert "missing scenario id" in self._tui(code=2)


def test_the_chosen_lab_is_drawn() -> None:
    app = _app(selected="ccna-route-001")

    async def script(pilot: Pilot) -> None:
        shown = _screen(app)
        assert "╭────╮   ╭────╮" in shown
        assert "│PC-A│   │PC-B│" in shown

    _drive(app, script)
