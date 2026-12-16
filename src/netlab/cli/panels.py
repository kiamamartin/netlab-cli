"""Framed screens for an interactive terminal.

These replace the plain text of :mod:`netlab.cli.ui` only when
:func:`enabled` says there is a terminal with room for them. Piped output and
narrow windows keep the plain text, so scripts see no difference.

Lab titles and objectives are author data and are always wrapped in ``Text``:
passed as strings, Rich would read ``[brackets]`` in them as markup.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from itertools import groupby

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from netlab.cli import ui
from netlab.diagram import render_diagram
from netlab.diagram.network_map import Cell, Drawing, MapDevice, MapLink, draw_map
from netlab.grading.models import Assessment
from netlab.network.state import NetworkState
from netlab.scenarios.schema import Scenario

MIN_WIDTH = 80
MAX_WIDTH = 100
_ACCENT = "cyan"
_BAR_WIDTH = 20
_PROMPT = re.compile(r"(?P<host>[^(>#]+)(?P<mode>\([^)]*\))?(?P<rest>.*)")


def enabled() -> bool:
    """Whether the framed look should be used."""
    return ui.out.is_terminal and not ui.out.is_dumb_terminal and ui.out.width >= MIN_WIDTH


def _width() -> int:
    return min(ui.out.width, MAX_WIDTH)


def _framed(
    content: RenderableType, title: str, *, style: str = _ACCENT, subtitle: str = ""
) -> Panel:
    return Panel(
        content,
        title=Text(title, style="bold"),
        title_align="left",
        subtitle=Text(subtitle, style="dim") if subtitle else None,
        subtitle_align="right",
        border_style=style,
    )


def _panel(
    content: RenderableType, title: str, *, style: str = _ACCENT, subtitle: str = ""
) -> None:
    ui.out.print(
        _framed(content, title, style=style, subtitle=subtitle),
        width=_width(),
        highlight=False,
    )


def score_style(percentage: int) -> str:
    """Green when complete, yellow when under way, red at nothing."""
    if percentage >= 100:
        return "green"
    return "yellow" if percentage else "red"


def score_cell(score: int | str | None) -> Text:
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
            score_cell(score),
        )
    _panel(table, "NetLab", subtitle="netlab start <lab>")
    if diagrams:
        for scenario, _score in labs:
            _panel(_diagram(scenario), scenario.id, style="dim")


def data_table(title: str, headings: Sequence[str], rows: Sequence[Sequence[Text]]) -> None:
    """A framed table whose last column takes the room that is left."""
    table = Table(box=box.SIMPLE_HEAD, expand=True, header_style="dim", pad_edge=False)
    for heading in headings[:-1]:
        table.add_column(heading, no_wrap=True)
    table.add_column(headings[-1], ratio=1)
    for row in rows:
        table.add_row(*row)
    _panel(table, title)


def _diagram(scenario: Scenario) -> Text:
    text = render_diagram(scenario.topology).rstrip()
    if max(len(line) for line in text.splitlines()) > _width() - 4:
        # Wrapped, the drawing would be unreadable.
        return Text(f"Too wide to draw here: netlab devices --scenario-id {scenario.id}")
    return Text(text)


_MAP_STYLES = {
    "up": "green",
    "down": "red",
    "cable": "grey62",
    "label": "dim",
    "router": "cyan",
    "switch": "blue",
    "host": "",
    "here": "bold yellow",
    "router name": "bold",
    "switch name": "bold",
    "host name": "bold",
    "here name": "bold yellow",
}


def _drawing(
    devices: Sequence[MapDevice],
    links: Sequence[MapLink],
    width: int,
    height: int | None = None,
    *,
    here: str | None = None,
    compact: bool = False,
) -> Drawing:
    """The map, without port names if it is too large with them."""
    drawing = draw_map(devices, links, here=here, compact=compact)
    too_wide = max(map(len, drawing.lines), default=0) > width
    if not compact and (too_wide or (height is not None and len(drawing.lines) > height)):
        drawing = draw_map(devices, links, here=here, compact=True)
    return drawing


def map_text(
    drawing: Drawing, over: Mapping[tuple[int, int], Cell] | None = None
) -> Text:
    """The map in colour. ``over`` has cells to draw on top: a character and its style."""
    text = Text(no_wrap=True)
    for y, line in enumerate(drawing.lines):
        if y:
            text.append("\n")
        cells = [(character, _MAP_STYLES.get(role, "")) for character, role in line]
        for (x, row), cell in (over or {}).items():
            if row == y and x < len(cells):
                cells[x] = cell
        for style, run in groupby(cells, key=lambda cell: cell[1]):
            text.append("".join(character for character, _style in run), style=style)
    return text


def lab_map(scenario: Scenario, width: int) -> Text | None:
    """The network of a lab that is not open, or ``None`` if it is too wide."""
    topology = scenario.topology
    devices = [MapDevice(device.name, device.type.value) for device in topology.devices]
    links = []
    for link in topology.links:
        source, _, source_port = link.source.ref.rpartition(":")
        destination, _, destination_port = link.destination.ref.rpartition(":")
        links.append(MapLink(source, source_port, destination, destination_port))
    text = map_text(_drawing(devices, links, width, compact=True))
    return text if max(map(len, text.plain.splitlines()), default=0) <= width else None


def live_map(
    state: NetworkState, here: str, width: int, height: int | None = None
) -> Drawing:
    """The network as it is now, with working and dead cables told apart."""
    devices = [
        MapDevice(device.node_id, device.device_type.value)
        for device in state.topology.devices.values()
    ]
    links = []
    for link in state.topology.links:
        one, other = link.source, link.destination
        links.append(
            MapLink(
                one.device,
                state.get_interface(one.device, one.interface).short_name,
                other.device,
                state.get_interface(other.device, other.interface).short_name,
                state.interface_is_up(one.device, one.interface),
            )
        )
    return _drawing(devices, links, width, height, here=here)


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


def _bar(earned: int, possible: int) -> Text:
    """Two different characters, so the bar also reads without colour."""
    filled = _BAR_WIDTH * earned // possible if possible else 0
    style = score_style(100 if earned >= possible else min(earned, 1))
    return Text.assemble(("█" * filled, style), ("░" * (_BAR_WIDTH - filled), "bright_black"))


def score_report(assessment: Assessment, hints: bool = False) -> str:
    """The assessment as panels, returned as text for the session to print.

    The score comes last so that a long list cannot scroll it out of view.
    """
    with ui.out.capture() as capture:
        ui.out.print(score_panels(assessment, hints=hints), width=_width(), highlight=False)
    return capture.get().rstrip("\n")


def score_panels(assessment: Assessment, *, hints: bool = False) -> Group:
    """The assessment as panels that fill the width they are given."""
    to_fix = _to_fix_panel(assessment, hints=hints)
    return Group(*([to_fix] if to_fix else []), _score_panel(assessment))


def _score_panel(assessment: Assessment) -> Panel:
    categories = Table.grid(padding=(0, 2))
    categories.add_column()
    categories.add_column(no_wrap=True)
    categories.add_column(no_wrap=True, justify="right")
    for category in assessment.categories:
        categories.add_row(
            Text(category.category),
            _bar(category.earned, category.possible),
            f"{category.earned}/{category.possible}",
        )
    passed = f"{len(assessment.passed_checks)} of {len(assessment.results)} checks passed"
    return _framed(
        Group(Text(assessment.scenario_title, style="bold"), Text(), categories),
        f"Score  {assessment.earned_points} / {assessment.total_points}",
        style=score_style(assessment.percentage),
        subtitle=passed,
    )


def _to_fix_panel(assessment: Assessment, *, hints: bool) -> Panel | None:
    unmet = [*assessment.partial_checks, *assessment.failed_checks]
    if not unmet:
        return None
    rows = Table.grid(padding=(0, 1), expand=True)
    rows.add_column(no_wrap=True)
    rows.add_column(ratio=1)
    rows.add_column(no_wrap=True, justify="right")
    for result in unmet:
        mark = Text("~", style="yellow") if result.is_partial else Text("✗", style="red")
        rows.add_row(
            mark,
            Text(result.description or result.requirement_id, style="bold"),
            Text(f"{result.points_earned}/{result.points_possible}", style="dim"),
        )
        facts = Table.grid(padding=(0, 2))
        facts.add_column(no_wrap=True, style="dim")
        facts.add_column()
        for label, value, style in (
            ("expected", result.expected, ""),
            ("found", result.actual, ""),
            ("hint", result.detail if hints else "", _ACCENT),
        ):
            if value:
                facts.add_row(label, Text(value, style=style))
        if facts.row_count:
            # One width for every label column, with or without hints.
            facts.columns[0].min_width = len("expected")
            rows.add_row("", facts, "")
    offer = not hints and any(result.detail for result in unmet)
    return _framed(
        rows, "To fix", style="red", subtitle="--hints shows how to fix these" if offer else ""
    )


def prompt_text(prompt: str) -> Text:
    """The prompt in colour blocks; its text stays exactly what IOS shows."""
    match = _PROMPT.fullmatch(prompt)
    assert match is not None
    return Text.assemble(
        (match["host"], f"black on {_ACCENT}"),
        (match["mode"] or "", "black on yellow"),
        match["rest"],
    )


def style_prompt(prompt: str) -> str:
    """:func:`prompt_text` as terminal text for the line console."""
    with ui.out.capture() as capture:
        ui.out.print(prompt_text(prompt), end="", soft_wrap=True, highlight=False)
    return capture.get()


__all__ = [
    "data_table",
    "enabled",
    "lab_table",
    "prompt_text",
    "score_panels",
    "score_report",
    "score_style",
    "style_prompt",
    "welcome",
]
