"""Framed screens for an interactive terminal.

These replace the plain text of :mod:`netlab.cli.ui` only when
:func:`enabled` says there is a terminal with room for them. Piped output and
narrow windows keep the plain text, so scripts see no difference.

Lab titles and objectives are author data and are always wrapped in ``Text``:
passed as strings, Rich would read ``[brackets]`` in them as markup.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from netlab.cli import ui
from netlab.diagram import render_diagram
from netlab.scenarios.schema import Scenario

MIN_WIDTH = 80
MAX_WIDTH = 100
_ACCENT = "cyan"


def enabled() -> bool:
    """Whether the framed look should be used."""
    return ui.out.is_terminal and not ui.out.is_dumb_terminal and ui.out.width >= MIN_WIDTH


def _width() -> int:
    return min(ui.out.width, MAX_WIDTH)


def _panel(
    content: RenderableType, title: str, *, style: str = _ACCENT, subtitle: str = ""
) -> None:
    ui.out.print(
        Panel(
            content,
            title=Text(title, style="bold"),
            title_align="left",
            subtitle=Text(subtitle, style="dim") if subtitle else None,
            subtitle_align="right",
            border_style=style,
            width=_width(),
        ),
        highlight=False,
    )


def score_style(percentage: int) -> str:
    """Green when complete, yellow when under way, red at nothing."""
    if percentage >= 100:
        return "green"
    return "yellow" if percentage else "red"


def _score_cell(score: int | str | None) -> Text:
    """A percentage, a problem to report, or ``None`` for a lab not started."""
    if score is None:
        return Text("–", style="dim")
    if isinstance(score, str):
        return Text(score, style="red")
    return Text(f"{score}%", style=score_style(score))


def lab_table(
    labs: Sequence[tuple[Scenario, int | str | None]], *, diagrams: bool = False
) -> None:
    """The lab list: one row per lab with the score of its saved session."""
    table = Table(
        box=box.SIMPLE_HEAD,
        expand=True,
        header_style="dim",
        pad_edge=False,
        collapse_padding=True,
    )
    table.add_column("Lab", no_wrap=True)
    table.add_column("Title", overflow="fold", ratio=1)
    for heading in ("Level", "Time", "Score"):
        table.add_column(heading, no_wrap=True)
    for scenario, score in labs:
        level = scenario.difficulty.value
        minutes = scenario.metadata.estimated_minutes
        table.add_row(
            Text(scenario.id, style=f"bold {_ACCENT}"),
            Text(scenario.title),
            Text(level, style=ui.difficulty_style(level)),
            f"{minutes}m" if minutes else "",
            _score_cell(score),
        )
    _panel(table, "NetLab", subtitle="netlab start <lab>")
    if diagrams:
        for scenario, _score in labs:
            _panel(_diagram(scenario), scenario.id, style="dim")


def _diagram(scenario: Scenario) -> Text:
    text = render_diagram(scenario.topology).rstrip()
    if max(len(line) for line in text.splitlines()) > _width() - 4:
        # Wrapped, the drawing would be unreadable.
        return Text(f"Too wide to draw here: netlab devices --scenario-id {scenario.id}")
    return Text(text)


def welcome(scenario: Scenario, hostname: str, *, resumed: bool = False) -> None:
    """The start screen; objectives come last, closest to the prompt."""
    level = scenario.difficulty.value
    facts = [(hostname, f"bold {_ACCENT}"), (level, ui.difficulty_style(level))]
    if scenario.metadata.estimated_minutes:
        facts.append((f"{scenario.metadata.estimated_minutes} min", "dim"))
    if resumed:
        facts.append(("resumed", "green"))
    summary = Text("  ·  ", style="dim").join(Text(text, style=style) for text, style in facts)
    _panel(
        Group(Text(scenario.title, style="bold"), summary, Text(), _diagram(scenario)),
        scenario.id,
    )
    if scenario.objectives:
        goals = Table.grid(padding=(0, 1))
        for objective in scenario.objectives:
            goals.add_row(Text("○", style="dim"), Text(objective))
        _panel(goals, "Objectives", style="yellow")
    keys = [("help", "commands"), ("exit", "quit")]
    if len(scenario.topology.devices) > 1:
        keys.insert(1, ("connect <device>", "switch"))
    footer = Text(" ")
    for key, meaning in keys:
        footer.append(key, style=f"bold {_ACCENT}").append(f" {meaning}   ", style="dim")
    footer.append("saved after every command", style="dim")
    ui.out.print(footer, highlight=False)


__all__ = ["enabled", "lab_table", "score_style", "welcome"]
