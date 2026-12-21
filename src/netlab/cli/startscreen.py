"""The start screen of ``netlab tui``: choose a lab, see how far you are.

It only returns the chosen lab; opening it is up to the caller. Like
``fullscreen`` it imports Textual, so import it only when it is used.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.geometry import Size
from textual.timer import Timer
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from netlab import __version__
from netlab.cli import panels, theme
from netlab.cli.fullscreen import MIN_WIDTH_FOR_SIDE
from netlab.scenarios.schema import Difficulty, Scenario

Score = int | str | None  # a percentage, a problem to report, or not started

_LEVELS = list(Difficulty)
# The order the README recommends. Other labs follow, easy and short ones first.
LEARNING_ORDER = (
    "ccna-vlan-001",
    "ccna-trunk-001",
    "ccna-mgmt-001",
    "ccna-cdp-001",
    "ccna-trunk-002",
    "ccna-stp-001",
    "ccna-bundle-001",
    "ccna-portsec-001",
    "ccna-ssh-001",
    "ccna-tshoot-001",
    "ccna-tshoot-002",
    "ccna-subnet-001",
    "ccna-route-001",
    "ccna-route-002",
    "ccna-tshoot-003",
    "ccna-ipv6-001",
    "ccna-ospf-001",
    "ccna-ospf-002",
    "ccna-hsrp-001",
    "ccna-acl-001",
    "ccna-dhcp-001",
    "ccna-snoop-001",
    "ccna-dai-001",
    "ccna-nat-001",
    "ccna-mon-001",
    "ccna-tshoot-004",
    "ccna-tshoot-005",
    "ccna-tshoot-006",
    "ccna-exam-001",
    "ccna-exam-002",
)


def _order(lab: Scenario) -> tuple[int, int, int, str]:
    known = LEARNING_ORDER.index(lab.id) if lab.id in LEARNING_ORDER else len(LEARNING_ORDER)
    return known, _LEVELS.index(lab.difficulty), lab.metadata.estimated_minutes or 0, lab.id


# --- Branding ---------------------------------------------------------------------

LOGO = (
    "███╗   ██╗███████╗████████╗██╗      █████╗ ██████╗ ",
    "████╗  ██║██╔════╝╚══██╔══╝██║     ██╔══██╗██╔══██╗",
    "██╔██╗ ██║█████╗     ██║   ██║     ███████║██████╔╝",
    "██║╚██╗██║██╔══╝     ██║   ██║     ██╔══██║██╔══██╗",
    "██║ ╚████║███████╗   ██║   ███████╗██║  ██║██████╔╝",
    "╚═╝  ╚═══╝╚══════╝   ╚═╝   ╚══════╝╚═╝  ╚═╝╚═════╝ ",
)
SMALL_LOGO = (
    "█▄ █ █▀▀ ▀█▀ █   ▄▀█ █▄▄",
    "█ ▀█ ██▄  █  █▄▄ █▀█ █▄█",
)
TAGLINE = "Build it. Break it. Fix it."
_HOPS = ("PC", "SW", "R1", "R2", "INET")
_FRAME = 0.03  # seconds
# Window in which the large logo fits above the labs and beside the progress,
# and the width below which even the small one needs the line for itself.
_ROOMY_WIDTH, _ROOMY_HEIGHT = 100, 30
_MIN_WIDTH_FOR_STATS = 70
_MAP_WIDTH = 40  # what #details leaves next to its border, padding and scrollbar
_SPACED_LIGHTS = 24  # 47 columns with a space between them: what 80 columns leave


def _blend(share: float) -> str:
    """A colour between the two of the logo."""
    red, green, blue = (
        round(a + (b - a) * share) for a, b in zip(theme.CYAN, theme.GREEN, strict=True)
    )
    return f"#{red:02x}{green:02x}{blue:02x}"


def logo_text(lines: Sequence[str], lit: int | None = None) -> Text:
    """The logo from cyan to green, with only the first ``lit`` columns switched on."""
    width = len(lines[0])
    lit = width if lit is None else lit
    text = Text(no_wrap=True)
    for number, line in enumerate(lines):
        if number:
            text.append("\n")
        for column, character in enumerate(line):
            on = column < lit
            text.append(character, style=_blend(column / width) if on else "grey23")
    return text


def cable_text(width: int, packet: int | None = None) -> Text:
    """A path through a network, ``width`` wide; ``packet`` is the column of a packet."""
    links = len(_HOPS) - 1
    names = sum(len(hop) for hop in _HOPS) + 2 * links
    room = max(width - names, links)
    text = Text(no_wrap=True)
    for number, hop in enumerate(_HOPS):
        text.append(hop, style="bold")
        if number < links:
            length = room // links + (number < room % links)
            text.append(f" {'─' * length} ", style="grey42")
    if packet is not None:
        for column in range(max(packet - 3, 0), min(packet + 1, len(text))):
            if text.plain[column] == "─":
                text.stylize(_blend(column / len(text)), column, column + 1)
        if packet < len(text) and text.plain[packet] == "─":
            plain = text.plain
            text.plain = f"{plain[:packet]}●{plain[packet + 1:]}"
    return text


def _state(score: Score) -> Text:
    """The light of a lab, like the one of a switch port."""
    if score is None:
        return Text("○", style="grey42")
    if isinstance(score, str):
        return Text("●", style="red")
    return Text("●", style="green" if score >= 100 else "yellow")


# --- The screen -------------------------------------------------------------------


class StartApp(App[str]):
    """The way in. ``run`` returns a lab id, or ``None`` to leave NetLab."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("q,ctrl+q,ctrl+c", "quit", "Quit", key_display="q", priority=True),
    ]
    CSS = """
    Screen { background: $background; }
    #hero { height: auto; padding: 1 2 0 2; }
    #logo { width: auto; margin-right: 4; }
    #stats { width: 1fr; height: auto; }
    #cable { height: auto; padding: 0 2; }
    #notice { height: auto; padding: 0 2; }
    #labs {
        width: 1fr; height: 1fr; padding: 0 1;
        border: round $primary; border-title-style: bold;
        border-subtitle-color: $muted; background: $background; scrollbar-size-vertical: 1;
    }
    #labs:focus { background-tint: transparent; }
    #labs > .option-list--option-highlighted { background: $primary 20%; }
    #details {
        width: 46; border: round $line; border-title-color: $muted;
        padding: 0 1; background: $background; scrollbar-size-vertical: 1;
    }
    .roomy #stats { margin-top: 1; }
    .roomy #cable { padding: 1 2; }
    """

    def __init__(
        self,
        labs: Sequence[tuple[Scenario, Score]],
        *,
        selected: str | None = None,
        notice: Text | None = None,
        intro: bool = False,
    ) -> None:
        """``intro`` lights the logo up from left to right."""
        super().__init__()
        theme.apply(self)
        self.labs = sorted(labs, key=lambda lab: _order(lab[0]))
        self._selected = selected
        self._notice = notice
        self._lit = 0 if intro and self.animation_level != "none" else len(LOGO[0])
        self._window = Size(0, 0)
        self._packet: int | None = None
        self._logo_timer: Timer | None = None
        self._packet_timer: Timer | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="hero"):
            yield Static(id="logo")
            yield Static(self._stats(), id="stats")
        yield Static(id="cable")
        if self._notice is not None:
            yield Static(self._notice, id="notice")
        with Horizontal():
            labs = OptionList(
                *(Option(self._row(lab, score), id=lab.id) for lab, score in self.labs),
                id="labs",
            )
            labs.border_title = "Choose a lab"
            yield labs
            with VerticalScroll(id="details", can_focus=False):
                yield Static(id="about")
        yield Footer()

    def on_mount(self) -> None:
        labs = self.query_one("#labs", OptionList)
        ids = [lab.id for lab, _score in self.labs]
        labs.highlighted = ids.index(self._selected) if self._selected in ids else 0
        labs.focus()
        if self._lit < len(LOGO[0]):
            self._logo_timer = self.set_interval(_FRAME, self._light_up)

    def on_resize(self, event: events.Resize) -> None:
        self._window = event.size  # ``self.size`` is still the old one here
        self.query_one("#details").display = event.size.width >= MIN_WIDTH_FOR_SIDE
        self.query_one("#stats").display = event.size.width >= _MIN_WIDTH_FOR_STATS
        self.screen.set_class(self._roomy, "roomy")
        self._draw_logo()
        self._draw_cable()

    @property
    def _roomy(self) -> bool:
        return self._window.width >= _ROOMY_WIDTH and self._window.height >= _ROOMY_HEIGHT

    # --- Movement: short, and only after something happened --------------------------

    def _draw_logo(self) -> None:
        # The small one is about half as wide, and lights up in the same time.
        lines = LOGO if self._roomy else SMALL_LOGO
        lit = self._lit * len(lines[0]) // len(LOGO[0])
        self.query_one("#logo", Static).update(logo_text(lines, lit))

    def _light_up(self) -> None:
        if not self.is_running:  # closing: the widgets are gone before the timers
            return
        self._lit += 2
        self._draw_logo()
        if self._lit >= len(LOGO[0]) and self._logo_timer is not None:
            self._logo_timer.stop()

    def _draw_cable(self) -> None:
        self.query_one("#cable", Static).update(cable_text(self._cable_width, self._packet))

    @property
    def _cable_width(self) -> int:
        return max(self._window.width - 4, 0)

    def _send_packet(self) -> None:
        if self._packet_timer is not None:
            self._packet_timer.stop()
        if self.animation_level == "none":
            return
        self._packet = 0
        self._packet_timer = self.set_interval(_FRAME, self._move_packet)

    def _move_packet(self) -> None:
        # A tick may also have been waiting when the timer was stopped.
        if not self.is_running or self._packet is None or self._packet_timer is None:
            return
        self._packet += max(self._cable_width // 30, 1)  # about a second for the way
        if self._packet >= self._cable_width:
            self._packet = None
            self._packet_timer.stop()
        self._draw_cable()

    # --- Content -----------------------------------------------------------------

    def _stats(self) -> Group:
        """The motto, a light for every lab, and what they mean."""
        # Spaced while they fit beside the small logo in 80 columns; closer together after.
        gap = " " if len(self.labs) <= _SPACED_LIGHTS else ""
        lights = Text(gap).join(_state(score) for _lab, score in self.labs)
        complete = sum(isinstance(score, int) and score >= 100 for _lab, score in self.labs)
        started = sum(score is not None for _lab, score in self.labs) - complete
        counts = Text.assemble(
            (f"{complete}", "bold green"), " complete  ",
            (f"{started}", "bold yellow"), " started  ",
            (f"{len(self.labs) - complete - started}", "bold"), " to go",
        )
        motto = Text.assemble((TAGLINE, "bold"), (f"  v{__version__}", "dim"))
        return Group(motto, lights, counts)

    def _row(self, lab: Scenario, score: Score) -> Table:
        row = Table.grid(padding=(0, 2, 0, 0), expand=True)
        row.add_column(width=1)
        row.add_column(width=max(len(other.id) for other, _score in self.labs), no_wrap=True)
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(width=max(len(level.value) for level in _LEVELS), no_wrap=True)
        scores = [panels.score_cell(other).cell_len for _lab, other in self.labs]
        row.add_column(width=max(4, *scores), justify="right", no_wrap=True)
        level = lab.difficulty.value
        row.add_row(
            _state(score),
            Text(lab.id, style="dim"),
            Text(lab.title),
            Text(level, style="dim"),
            panels.score_cell(score),
        )
        return row

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        lab, score = self.labs[event.option_index]
        details = self.query_one("#details", VerticalScroll)
        details.border_title = lab.title
        details.scroll_home(animate=False)
        self.query_one("#about", Static).update(_about(lab, score))
        verb = "starts" if score is None else "continues"
        event.option_list.border_subtitle = f"↑↓ choose · Enter {verb}"
        self._send_packet()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.exit(event.option.id)


def _about(lab: Scenario, score: Score) -> Group:
    minutes = lab.metadata.estimated_minutes
    facts = Table.grid(padding=(0, 2, 0, 0))
    facts.add_column(style="dim", no_wrap=True)
    facts.add_column()
    facts.add_row("Level", lab.difficulty.value)
    if minutes:
        facts.add_row("Time", f"{minutes} minutes")
    if lab.metadata.skills:
        facts.add_row("Topics", ", ".join(skill.value for skill in lab.metadata.skills))
    facts.add_row("Devices", ", ".join(device.name for device in lab.topology.devices))
    if score is None:
        facts.add_row("Progress", "not started")
    else:
        facts.add_row("Progress", panels.score_cell(score))
    goals = Table.grid(padding=(0, 1))
    for objective in lab.objectives:
        goals.add_row(Text("•", style="dim"), Text(objective))
    heading = [Text("\nObjectives", style="bold")] if lab.objectives else []
    network = panels.lab_map(lab, _MAP_WIDTH)
    drawing = [Text(), network] if network is not None else []
    return Group(facts, *drawing, *heading, goals)


__all__ = ["LEARNING_ORDER", "Score", "StartApp"]
