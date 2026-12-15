"""The full-screen lab: network, objectives and console together.

A different front end to the same :class:`~netlab.ios.machine.CliSession` that
the line console drives, so commands, grading and saved sessions are identical.
This module only lays out and routes keys.

It imports Textual, which is slow to load: import it only when it is used.
"""

from __future__ import annotations

from collections.abc import Callable

from rich.console import RenderableType
from rich.table import Table
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Input, RichLog, Static

from netlab.cli import panels
from netlab.core.errors import NetLabError
from netlab.grading.models import Assessment
from netlab.ios import CliSession, SessionExit
from netlab.network.state import NetworkState
from netlab.scenarios.schema import Scenario

# ``show`` output is up to 79 columns wide. In a window too narrow for that next
# to the side panels, they are hidden and the console drops its side borders.
MIN_WIDTH_FOR_SIDE = 116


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


class LabApp(App[None]):
    """One lab on one screen. ``run`` returns when the student leaves."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f3", "toggle_side", "Network and objectives", priority=True),
        Binding("pageup", "scroll_log(-1)", "Scroll up", priority=True),
        Binding("pagedown", "scroll_log(1)", "Scroll down", priority=True),
        Binding("ctrl+q", "quit", "Quit", priority=True),
    ]
    CSS = """
    #title { height: 1; background: $panel; }
    #side { width: 32; }
    #network, #objectives { border: round $primary; padding: 0 1; height: auto; }
    #objectives { border: round $warning; }
    #console { border: round $success; padding: 0 1; }
    .narrow #console { border-left: none; border-right: none; padding: 0; }
    #log { height: 1fr; scrollbar-size-vertical: 1; background: $background; }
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
        notice: str | None = None,
    ) -> None:
        """``save`` stores progress for the named device, raising on failure."""
        super().__init__()
        self.scenario = scenario
        self.state = state
        self.notice = notice
        self.session = CliSession(
            state, hostname, scenario=scenario, render_report=self._hold_report
        )
        self._save = save
        self._save_failed = False
        self._report: RenderableType | None = None
        self._side_wanted: bool | None = None  # None: whatever the width allows

    # --- Layout ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static(
            Text.assemble(
                (" NetLab ", "black on cyan"), f" {self.scenario.id} · {self.scenario.title}"
            ),
            id="title",
        )
        with Horizontal():
            with VerticalScroll(id="side", can_focus=False):
                yield Static(id="network")
                if self.scenario.objectives:
                    yield Static(self._objectives(), id="objectives")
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
        for panel in self.query("#objectives"):
            panel.border_title = "Objectives"
        if self.notice:
            self.console_log.write(Text(self.notice, style="yellow"))
        self.refresh_panels()
        self.query_one(CommandInput).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._arrange(event.size.width)

    def _arrange(self, width: int) -> None:
        roomy = width >= MIN_WIDTH_FOR_SIDE
        self.screen.set_class(not roomy, "narrow")
        self.query_one("#side").display = roomy if self._side_wanted is None else self._side_wanted

    @property
    def console_log(self) -> RichLog:
        return self.query_one("#log", RichLog)

    @property
    def prompt_line(self) -> str:
        return f"{self.session.prompt()} "

    def refresh_panels(self) -> None:
        self.query_one("#prompt", Static).update(panels.prompt_text(self.prompt_line))
        self.query_one("#network", Static).update(self.network_text)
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

    def _objectives(self) -> Table:
        goals = Table.grid(padding=(0, 1))
        for objective in self.scenario.objectives:
            goals.add_row(Text("•", style="dim"), Text(objective))
        return goals

    # --- Console -----------------------------------------------------------------

    def _hold_report(self, assessment: Assessment, hints: bool) -> str:
        self._report = panels.score_panels(assessment, hints=hints)
        return ""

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
        if self._report is not None:
            log.write(self._report, expand=True)
            self._report = None
        self.refresh_panels()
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

    def action_toggle_side(self) -> None:
        self._side_wanted = not self.query_one("#side").display
        self._arrange(self.size.width)

    def action_scroll_log(self, direction: int) -> None:
        if direction < 0:
            self.console_log.scroll_page_up(animate=False)
        else:
            self.console_log.scroll_page_down(animate=False)


__all__ = ["CommandInput", "LabApp"]
