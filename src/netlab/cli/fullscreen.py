"""The full-screen lab: network, objectives and console together.

A different front end to the same :class:`~netlab.ios.machine.CliSession` that
the line console drives, so commands, grading and saved sessions are identical.
This module only lays out and routes keys.

It imports Textual, which is slow to load: import it only when it is used.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from rich.console import RenderableType
from rich.table import Table
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical, VerticalScroll
from textual.geometry import Size
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Footer, Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from netlab import instructor
from netlab.cli import panels, theme
from netlab.core.errors import NetLabError
from netlab.diagram.network_map import Cell, Drawing
from netlab.grading import Assessment, grade
from netlab.ios import CliSession, SessionExit
from netlab.network.ping_path import Crossing, PingPath, ping_path
from netlab.network.state import NetworkState
from netlab.scenarios.schema import Scenario

# ``show`` output is up to 79 columns wide. In a window too narrow for that next
# to the side panels, they are hidden and the console drops its side borders.
MIN_WIDTH_FOR_SIDE = 116
_SIDE_WIDTH = 32  # as in the CSS of #side
# Rows the console keeps, frame included; the map goes above it if the rest is enough.
_MIN_CONSOLE_HEIGHT = 12
_FRAME = 0.03  # seconds
_FRAMES_PER_WAY = 35  # at most: about a second for the request and for the reply
_Cells = dict[tuple[int, int], Cell]


class CommandInput(Input):
    """The command line, with the keys of the line console."""

    BINDINGS = [
        Binding("up", "recall(-1)", show=False),
        Binding("down", "recall(1)", show=False),
        Binding("ctrl+c", "interrupt", show=False),
        Binding("ctrl+d", "end_of_input", show=False),
    ]

    def __init__(self, run: Callable[[str], None], **options: object) -> None:
        super().__init__(select_on_focus=False, compact=True, **options)  # type: ignore[arg-type]
        self._run_command = run
        self._entered: list[str] = []
        self._position = 0
        self._draft = ""

    def enter(self, command: str) -> None:
        if command.strip():
            self._entered.append(command)
        self._position = len(self._entered)
        self.value = ""
        self._run_command(command)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.enter(event.value)

    def on_paste(self, event: events.Paste) -> None:
        """Run every complete pasted line; Textual would keep only the first."""
        event.prevent_default()
        event.stop()
        *complete, rest = event.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for line in complete:
            self.insert_text_at_cursor(line)
            self.enter(self.value)
        self.insert_text_at_cursor(rest)

    def action_recall(self, step: int) -> None:
        position = self._position + step
        if not 0 <= position <= len(self._entered):
            return
        if self._position == len(self._entered):
            self._draft = self.value
        self._position = position
        self.value = [*self._entered, self._draft][position]
        self.cursor_position = len(self.value)

    def action_interrupt(self) -> None:
        if self.selected_text:
            self.action_copy()
        elif self.value:
            self.value = ""
        else:
            self.app.exit()

    def action_end_of_input(self) -> None:
        if self.value:
            self.action_delete_right()
        else:
            self.app.exit()


class DevicePicker(ModalScreen[str | None]):
    """Choose a device; dismissed with its name, or ``None`` to stay."""

    BINDINGS = [Binding("escape,f2", "dismiss(None)", "Cancel", priority=True)]
    CSS = """
    DevicePicker { align: center middle; }
    DevicePicker OptionList {
        width: 36; height: auto; max-height: 80%;
        border: round $primary; background: $background;
    }
    """

    def __init__(self, session: CliSession, state: NetworkState) -> None:
        super().__init__()
        self._session = session
        self._devices = list(state.topology.devices.values())

    def compose(self) -> ComposeResult:
        choices = OptionList(
            *(
                Option(
                    Text.assemble(
                        (device.node_id, "bold"), (f"  {device.device_type.value}", "dim")
                    ),
                    id=device.node_id,
                )
                for device in self._devices
            )
        )
        choices.border_title = "Switch device"
        choices.border_subtitle = "Enter connects, Esc cancels"
        choices.highlighted = self._devices.index(self._session.device)
        yield choices

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class MapScreen(ModalScreen[None]):
    """The map on a screen of its own, for windows without room next to the console."""

    BINDINGS = [Binding("escape,f7", "dismiss(None)", "Back to the lab", priority=True)]
    # No frame: the largest lab needs all 80 columns of a small window.
    CSS = """
    MapScreen { background: $background; }
    #map-title, #map-key { height: 1; width: 1fr; background: $panel; }
    #map-area { height: 1fr; align: center middle; }
    #map { width: auto; height: auto; }
    """

    def __init__(self, title: str, state: NetworkState, here: str) -> None:
        super().__init__()
        self._title = title
        self._state = state
        self._here = here

    def compose(self) -> ComposeResult:
        yield Static(
            Text(f" {self._title}", style="bold", overflow="ellipsis", no_wrap=True),
            id="map-title",
        )
        with ScrollableContainer(id="map-area"):
            yield Static(id="map")
        yield Static(
            Text.assemble(
                (" ●━━● ", "green"), "up  ",
                (" ○╌╌○ ", "red"), "down  ",
                (" ▶ ", "bold cyan"), "your device",
            ),
            id="map-key",
        )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#map-area").focus()  # so that the arrow keys scroll

    def on_resize(self, event: events.Resize) -> None:
        self.query_one("#map", Static).update(
            panels.map_text(panels.live_map(self._state, self._here, event.size.width))
        )


def _ping_frames(drawing: Drawing, path: PingPath) -> Iterator[_Cells]:
    """What to draw over the map, frame by frame; the last one stays."""

    def travel(crossings: tuple[Crossing, ...], style: str) -> Iterator[_Cells]:
        way = [
            cell for c in crossings for cell in drawing.cables.get((c.device, c.port), [])
        ]
        # Short ways go slower, or they would be over before anyone looks.
        frames = min(3 * len(way), _FRAMES_PER_WAY)
        for frame in range(1, frames + 1):
            end = -(-frame * len(way) // frames)
            trail = way[max(end - 3, 0) : end]
            yield {cell: ("•", style) for cell in trail[:-1]} | {trail[-1]: ("●", style)}

    yield from travel(path.request, "bold bright_yellow")
    yield from travel(path.reply, "bold bright_cyan")
    middle, top = drawing.devices[path.ends_at]
    mark, style = ("✓", "bold black on green") if path.answered else ("✗", "bold white on red")
    yield {(middle - 1 + n, top): (character, style) for n, character in enumerate(f" {mark} ")}


class LabApp(App[None]):
    """One lab on one screen. ``run`` returns when the student leaves."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f1", "help", "Help", priority=True),
        Binding("f2", "pick_device", "Devices", priority=True),
        Binding("f3", "toggle_side", "Panels", priority=True),
        # F4, F7 and F8 are named in the panel titles and by F1: the footer is full at 80 columns.
        Binding("f4", "show_objectives", show=False, priority=True),
        Binding("f5", "submit(False)", "Submit", priority=True),
        Binding("f6", "submit(True)", "Hints", priority=True),
        Binding("f7", "show_map", show=False, priority=True),
        Binding("f8", "explain", show=False, priority=True),
        Binding("pageup", "scroll_log(-1)", "Scroll", key_display="pgup/dn", priority=True),
        Binding("pagedown", "scroll_log(1)", show=False, priority=True),
        Binding("ctrl+q", "quit", "Quit", priority=True),
    ]
    CSS = """
    #bar { height: 1; background: $panel; }
    #title { width: 1fr; }
    #score { width: auto; }
    #side { width: 32; scrollbar-size-vertical: 1; }
    #network, #objectives, #result, #map-pane {
        border: round $line; border-title-color: $muted; border-subtitle-color: $muted;
        height: auto;
    }
    #network, #objectives, #result { padding: 0 1; }
    #result { display: none; }
    #map-pane { align-horizontal: center; }
    #live-map { width: auto; height: auto; }
    /* Where you type, so the one panel that stands out. */
    #console { border: round $primary; border-title-style: bold; padding: 0 1; }
    .narrow #console { border-left: none; border-right: none; padding: 0; }
    /* As high as its text, so that the command line follows the last output. */
    #log { height: auto; min-height: 1; scrollbar-size-vertical: 1; background: $background; }
    #line { height: 1; }
    #prompt { width: auto; }
    CommandInput { width: 1fr; background: $background; }
    """

    def __init__(
        self,
        scenario: Scenario,
        state: NetworkState,
        hostname: str,
        *,
        save: Callable[[str], None],
        record: Callable[[Assessment, bool], None] = lambda assessment, hints: None,
        notice: str | None = None,
        explain: Callable[[Scenario, Assessment], str] = instructor.explain,
    ) -> None:
        """``save`` stores progress for the named device and ``record`` a submit.

        Both raise on failure, which is shown without ending the lab. ``explain``
        puts the last submit into words for F8; it may take long, and raise.
        """
        super().__init__()
        theme.apply(self)
        self.scenario = scenario
        self.state = state
        self.notice = notice
        self.session = CliSession(
            state, hostname, scenario=scenario, render_report=self._hold_report,
            on_ping=self._hold_ping,
        )
        self._save = save
        self._save_failed = False
        self._record = record
        self._explain = explain
        self._submitted: Assessment | None = None
        self._explaining = False
        self._report: RenderableType | None = None
        self._side_wanted: bool | None = None  # None: whatever the width allows
        self._map_wanted = True  # shown if there is room
        self._drawn: Drawing | None = None
        self._outcome = ""
        self._window = Size(0, 0)
        self._pinged: tuple[str, str] | None = None  # by the command that is running
        self._frames: Iterator[_Cells] = iter(())
        self._ping_timer: Timer | None = None
        self._log_room = 0

    # --- Layout ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="bar"):
            yield Static(
                Text.assemble(
                    (" NetLab ", "bold black on cyan"),
                    f" {self.scenario.id} · {self.scenario.title}",
                    overflow="ellipsis",
                    no_wrap=True,
                ),
                id="title",
            )
            yield Static(id="score")
        with Horizontal():
            with VerticalScroll(id="side", can_focus=False):
                if self.scenario.objectives:
                    yield Static(self._objectives(), id="objectives")
                yield Static(id="result")
                yield Static(id="network")
            with Vertical():
                with Vertical(id="map-pane"):
                    yield Static(id="live-map")
                with Vertical(id="console"):
                    log = RichLog(id="log", wrap=True, min_width=1)
                    log.can_focus = False  # typing always goes to the command line
                    yield log
                    with Horizontal(id="line"):
                        yield Static(id="prompt")
                        yield CommandInput(self.run_command)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#network").border_title = "Network"
        self.query_one("#map-pane").border_title = "Map · F7"
        self.query_one("#result").border_title = "Last submit"
        for panel in self.query("#objectives"):
            panel.border_title = "Objectives · F4"
        if self.notice:
            self.console_log.write(Text(self.notice, style="yellow"))
        self.refresh_panels()
        self.query_one(CommandInput).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._window = event.size  # ``self.size`` is still the old one here
        self._arrange()

    def _arrange(self) -> None:
        roomy = self._window.width >= MIN_WIDTH_FOR_SIDE
        main = self.screen_stack[0]  # the device picker may be on top
        main.set_class(not roomy, "narrow")
        main.query_one("#side").display = (
            roomy if self._side_wanted is None else self._side_wanted
        )
        self._draw_map()

    def _fitting_map(self) -> Drawing | None:
        """The map for the room above the console, or ``None`` if that is too small."""
        side = self.screen_stack[0].query_one("#side").display
        width = self._window.width - (_SIDE_WIDTH if side else 0) - 2
        height = self._window.height - 2 - _MIN_CONSOLE_HEIGHT - 2  # bars and frame
        drawing = panels.live_map(self.state, self.session.device.node_id, width, height)
        widest = max(map(len, drawing.lines), default=0)
        fits = len(drawing.lines) <= height and widest <= width
        return drawing if fits else None

    def _draw_map(self) -> None:
        main = self.screen_stack[0]
        drawing = self._fitting_map() if self._map_wanted else None
        if self._ping_timer is not None:  # its frames were made for the old map
            self._ping_timer.stop()
            self._ping_timer = None
        self._drawn = drawing
        pane = main.query_one("#map-pane")
        pane.display = drawing is not None
        main.query_one("#network").display = drawing is None  # it says the same as the map
        pane.border_subtitle = ""
        above = 0
        if drawing is not None:
            main.query_one("#live-map", Static).update(panels.map_text(drawing))
            above = len(drawing.lines) + 2
        # What is left for output: without both bars, the frame and the command line.
        log = main.query_one("#log", RichLog)
        room = max(self._window.height - above - 5, 1)
        if room != self._log_room:
            self._log_room = room
            at_end = log.is_vertical_scroll_end
            log.styles.max_height = room
            if at_end:  # a lower log would otherwise lose its last lines from view
                self.call_after_refresh(log.scroll_end, animate=False)

    @property
    def console_log(self) -> RichLog:
        return self.query_one("#log", RichLog)

    @property
    def prompt_line(self) -> str:
        return f"{self.session.prompt()} "

    def refresh_panels(self) -> None:
        self.query_one("#prompt", Static).update(panels.prompt_text(self.prompt_line))
        self.query_one("#network", Static).update(self.network_text)
        self._draw_map()
        self.query_one("#console").border_title = self.session.device.node_id

    @property
    def network_text(self) -> Text:
        """Every device with its cables; a filled dot is a working link."""
        rows: list[Text] = []
        for device in self.state.topology.devices.values():
            here = device is self.session.device
            rows.append(
                Text.assemble(
                    ("▶ " if here else "  ", "cyan"),
                    (device.node_id, "bold reverse" if here else "bold"),
                    (f"  {device.device_type.value}", "dim"),
                )
            )
            for name in device.interface_names:
                far_end = self.state.connected_endpoint(device.node_id, name)
                if far_end is None:
                    continue
                up = self.state.interface_is_up(device.node_id, name)
                other = self.state.get_interface(far_end.device, far_end.interface)
                rows.append(
                    Text.assemble(
                        "    ",
                        ("● ", "green") if up else ("○ ", "red"),
                        device.get_interface(name).short_name,
                        (f" ─ {far_end.device} {other.short_name}", "dim"),
                    )
                )
        return Text("\n").join(rows)

    # --- Pings on the map --------------------------------------------------------

    def _hold_ping(self, source: str, address: str) -> None:
        """Keep it until the map has been drawn again after the command."""
        self._pinged = source, address

    def _show_ping(self) -> None:
        if self._pinged is None:
            return
        (source, address), self._pinged = self._pinged, None
        if self._drawn is None:
            return
        path = ping_path(self.state, source, address)
        frames = list(_ping_frames(self._drawn, path))
        self._outcome = (
            f"{address}: answered" if path.answered else f"{address}: lost at {path.ends_at}"
        )
        self._frames = iter(frames[-1:] if self.animation_level == "none" else frames)
        self._ping_timer = self.set_interval(_FRAME, self._move_ping)
        self._move_ping()

    def _move_ping(self) -> None:
        # A tick may also have been waiting when the timer was stopped.
        if not self.is_running or self._ping_timer is None or self._drawn is None:
            return
        main = self.screen_stack[0]
        cells = next(self._frames, None)
        if cells is None:
            self._ping_timer.stop()
            self._ping_timer = None
            main.query_one("#map-pane").border_subtitle = self._outcome
            return
        main.query_one("#live-map", Static).update(panels.map_text(self._drawn, cells))

    def _objectives(self) -> Table:
        goals = Table.grid(padding=(0, 1))
        for objective in self.scenario.objectives:
            goals.add_row(Text("•", style="dim"), Text(objective))
        return goals

    # --- Console -----------------------------------------------------------------

    def _hold_report(self, assessment: Assessment, hints: bool) -> str:
        """Keep the report for :meth:`_show_report`, which can fit it to the log."""
        self._report = panels.score_panels(assessment, hints=hints)
        self._submitted = assessment
        self._show_result(assessment)
        try:
            self._record(assessment, hints)
        except NetLabError as exc:
            self.console_log.write(
                Text(f"This submit is not in your history: {exc}", style="bold red")
            )
        return ""

    def _show_report(self) -> None:
        if self._report is not None:
            self.console_log.write(self._report, expand=True)
            self._report = None

    def _show_result(self, assessment: Assessment) -> None:
        """The outcome of the last submit. Never updated in between: live marks
        would tell students what is right before they submit."""
        rows = []
        for category in assessment.categories:
            if category.earned >= category.possible:
                mark = ("✓ ", "green")
            else:
                mark = ("~ ", "yellow") if category.earned else ("✗ ", "red")
            points = f" {category.earned}/{category.possible}"
            rows.append(Text.assemble(mark, category.category, (points, "dim")))
        result = self.query_one("#result", Static)
        result.update(Text("\n").join(rows))
        result.border_subtitle = "F8 explains"
        result.display = True
        self.query_one("#score", Static).update(
            Text.assemble(
                "Last submit ",
                (
                    f"{assessment.earned_points} / {assessment.total_points} ",
                    f"bold {panels.score_style(assessment.percentage)}",
                ),
            )
        )

    def run_command(self, command: str) -> None:
        """Run one line exactly as the line console does."""
        log = self.console_log
        log.write(panels.prompt_text(self.prompt_line).append(command))
        try:
            output = self.session.execute(command)
        except SessionExit:
            self.exit()
            return
        if output:
            log.write(Text(output))
        self._show_report()
        self.refresh_panels()
        self._show_ping()
        is_command = bool(command.strip()) and not command.lstrip().startswith("!")
        if is_command and self.session.history[-1].ok:
            self._store()

    def _store(self) -> None:
        try:
            self._save(self.session.device.node_id)
        except NetLabError as exc:
            if not self._save_failed:
                self.console_log.write(
                    Text(f"Autosave failed, progress is not on disk: {exc}", style="bold red")
                )
            self._save_failed = True

    # --- Keys --------------------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """While the device picker or the map is open, only its own keys and quitting work."""
        return len(self.screen_stack) == 1 or action == "quit"

    def action_help(self) -> None:
        self.run_command("help")
        self.console_log.write(
            Text(
                "F4 shows the objectives of this lab, F7 a map of its network. After a submit, "
                "F8 asks the instructor to explain the result.",
                style="dim",
            )
        )

    def action_pick_device(self) -> None:
        def connect(node_id: str | None) -> None:
            if node_id is not None and node_id != self.session.device.node_id:
                self.run_command(f"connect {node_id}")

        self.push_screen(DevicePicker(self.session, self.state), connect)

    def action_show_map(self) -> None:
        """Show or hide the map; without room for it, open it on its own screen."""
        if self._fitting_map() is not None:
            self._map_wanted = not self._map_wanted
            self._draw_map()
            return
        title = f"{self.scenario.id} · {self.scenario.title}"
        self.push_screen(MapScreen(title, self.state, self.session.device.node_id))

    def action_submit(self, hints: bool) -> None:
        """Grade from any mode; the ``submit`` command needs privileged EXEC."""
        self.console_log.write(Text("Submitted with hints" if hints else "Submitted", style="dim"))
        self._hold_report(grade(self.scenario, self.state), hints)
        self._show_report()

    def action_explain(self) -> None:
        """Explain the last submit, not the network as it is now: live marks would
        tell students what is right before they submit."""
        log = self.console_log
        if self._submitted is None:
            log.write(Text("Submit first with F5, then F8 explains the result.", style="dim"))
            return
        if self._explaining:
            log.write(Text("The instructor is still working on the last submit.", style="dim"))
            return
        self._explaining = True
        assessment = self._submitted  # the one shown now, even if another submit follows
        log.write(Text("Asking the instructor about the last submit...", style="dim"))
        self.run_worker(lambda: self._ask_instructor(assessment), thread=True, group="instructor")

    def _ask_instructor(self, assessment: Assessment) -> None:
        """Runs in a thread, so that the console keeps working meanwhile."""
        try:
            answer = Text(self._explain(self.scenario, assessment))
            title = Text("Instructor", style="bold cyan")
        except NetLabError as exc:
            answer = Text(str(exc), style="yellow")
            title = Text("The instructor is not available", style="bold yellow")
        except Exception as exc:  # noqa: BLE001 - never let it end the lab
            answer = Text(f"{type(exc).__name__}: {exc}", style="yellow")
            title = Text("The instructor failed", style="bold yellow")
        self.call_from_thread(self._show_explanation, title, answer)

    def _show_explanation(self, title: Text, answer: Text) -> None:
        self._explaining = False
        self.console_log.write(title)
        self.console_log.write(answer)
        self.console_log.write(
            Text(
                "Found and Fix come from the grader, as does the score. Why is written by "
                "the local model and can be wrong.",
                style="dim",
            )
        )

    def action_show_objectives(self) -> None:
        """Print them in the console: the side panel may be hidden or too short."""
        self.console_log.write(Text("Objectives", style="bold"))
        for objective in self.scenario.objectives or ["This lab lists none."]:
            self.console_log.write(Text(f"• {objective}"))

    def action_toggle_side(self) -> None:
        self._side_wanted = not self.query_one("#side").display
        self._arrange()

    def action_scroll_log(self, direction: int) -> None:
        if direction < 0:
            self.console_log.scroll_page_up(animate=False)
        else:
            self.console_log.scroll_page_down(animate=False)


__all__ = ["CommandInput", "DevicePicker", "LabApp", "MapScreen"]
