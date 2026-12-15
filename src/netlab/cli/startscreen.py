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
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from netlab.cli import panels, ui
from netlab.cli.fullscreen import MIN_WIDTH_FOR_SIDE
from netlab.scenarios.schema import Difficulty, Scenario

Score = int | str | None  # a percentage, a problem to report, or not started

_LEVELS = list(Difficulty)
# The order the README recommends. Other labs follow, easy and short ones first.
LEARNING_ORDER = (
    "ccna-vlan-001",
    "ccna-trunk-001",
    "ccna-trunk-002",
    "ccna-tshoot-001",
    "ccna-tshoot-002",
    "ccna-route-001",
    "ccna-tshoot-003",
    "ccna-ospf-001",
    "ccna-acl-001",
    "ccna-dhcp-001",
    "ccna-nat-001",
    "ccna-tshoot-004",
    "ccna-exam-001",
)


def _order(lab: Scenario) -> tuple[int, int, int, str]:
    known = LEARNING_ORDER.index(lab.id) if lab.id in LEARNING_ORDER else len(LEARNING_ORDER)
    return known, _LEVELS.index(lab.difficulty), lab.metadata.estimated_minutes or 0, lab.id


class StartApp(App[str]):
    """The lab list. ``run`` returns a lab id, or ``None`` to leave NetLab."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("q,ctrl+q,ctrl+c", "quit", "Quit", key_display="q", priority=True),
    ]
    CSS = """
    #bar { height: 1; background: $panel; }
    #title { width: 1fr; }
    #count { width: auto; }
    #notice { height: auto; padding: 0 1; }
    #labs {
        width: 1fr; height: 1fr; padding: 0 1;
        border: round $success; background: $background;
    }
    #labs > .option-list--option-highlighted { background: $primary 35%; }
    #details { width: 46; border: round $primary; padding: 0 1; background: $background; }
    """

    def __init__(
        self,
        labs: Sequence[tuple[Scenario, Score]],
        *,
        selected: str | None = None,
        notice: Text | None = None,
    ) -> None:
        super().__init__()
        self.labs = sorted(labs, key=lambda lab: _order(lab[0]))
        self._selected = selected
        self._notice = notice

    def compose(self) -> ComposeResult:
        with Horizontal(id="bar"):
            yield Static(
                Text.assemble(
                    (" NetLab ", "black on cyan"), " Choose a lab",
                    overflow="ellipsis", no_wrap=True,
                ),
                id="title",
            )
            started = sum(score is not None for _lab, score in self.labs)
            yield Static(f"{started} of {len(self.labs)} labs started ", id="count")
        if self._notice is not None:
            yield Static(self._notice, id="notice")
        with Horizontal():
            labs = OptionList(
                *(Option(self._row(lab, score), id=lab.id) for lab, score in self.labs),
                id="labs",
            )
            labs.border_title = "Labs"
            labs.border_subtitle = "↑↓ choose · Enter opens"
            yield labs
            with VerticalScroll(id="details", can_focus=False):
                yield Static(id="about")
        yield Footer()

    def on_mount(self) -> None:
        labs = self.query_one("#labs", OptionList)
        ids = [lab.id for lab, _score in self.labs]
        labs.highlighted = ids.index(self._selected) if self._selected in ids else 0
        labs.focus()

    def on_resize(self, event: events.Resize) -> None:
        self.query_one("#details").display = event.size.width >= MIN_WIDTH_FOR_SIDE

    def _row(self, lab: Scenario, score: Score) -> Table:
        row = Table.grid(padding=(0, 2, 0, 0), expand=True)
        row.add_column(width=max(len(other.id) for other, _score in self.labs), no_wrap=True)
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(width=max(len(level.value) for level in _LEVELS), no_wrap=True)
        scores = [panels.score_cell(other).cell_len for _lab, other in self.labs]
        row.add_column(width=max(4, *scores), justify="right", no_wrap=True)
        level = lab.difficulty.value
        row.add_row(
            Text(lab.id, style="bold cyan"),
            Text(lab.title),
            Text(level, style=ui.difficulty_style(level)),
            panels.score_cell(score),
        )
        return row

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        lab, score = self.labs[event.option_index]
        details = self.query_one("#details", VerticalScroll)
        details.border_title = lab.title
        details.scroll_home(animate=False)
        self.query_one("#about", Static).update(_about(lab, score))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.exit(event.option.id)


def _about(lab: Scenario, score: Score) -> Group:
    minutes = lab.metadata.estimated_minutes
    facts = Table.grid(padding=(0, 2, 0, 0))
    facts.add_column(style="dim", no_wrap=True)
    facts.add_column()
    level = lab.difficulty.value
    facts.add_row("Level", Text(level, style=ui.difficulty_style(level)))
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
    return Group(facts, *heading, goals)


__all__ = ["LEARNING_ORDER", "Score", "StartApp"]
