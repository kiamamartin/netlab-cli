"""Terminal presentation layer for the NetLab CLI.

One printer, one message vocabulary, one set of dividing lines: the CLI's
whole visual language lives here so command handlers say *what* happened and
this module decides *how* it looks. Modeled on Argenta's presentation
concepts (https://argenta.wiki/):

- a single ``printer`` — a rich ``Console`` (stdout) plus an err console,
  replacing the scattered ``typer.echo``/``typer.secho`` calls;
- *system messages* with fixed styling: :func:`info`, :func:`success`,
  :func:`warning`, :func:`error` (Argenta's ``override_system_messages``
  vocabulary: every failure reads the same way);
- *dividing lines* that structure output into blocks — :func:`rule` is the
  static line, :func:`fit_rule` the dynamic one sized to its content
  (Argenta's ``StaticDividingLine`` / ``DynamicDividingLine``);
- *welcome and farewell* framing for sessions via :func:`banner` /
  :func:`farewell` (Argenta's ``initial_message`` / ``farewell_message``);
- :func:`fail` — the one system handler every command routes errors through,
  so no domain error ever escapes as a Python traceback.

Output contract (asserted in ``tests/unit/test_cli_ui.py``):

- verbatim: ``markup=False`` (``[beginner]`` stays literal) and
  ``soft_wrap=True`` (rich never re-wraps or crops; the terminal wraps);
- plain when redirected — no ANSI escapes when the stream is not a TTY
  (piped output and ``CliRunner`` captures stay byte-for-byte stable);
- stdout for content, stderr for warnings/errors — same split as before.
"""

from __future__ import annotations

from typing import NoReturn

import typer
from rich.console import Console
from rich.text import Text

RULE_CHARACTER = "─"
MIN_RULE_WIDTH = 25
MAX_RULE_WIDTH = 80

#: The one stdout printer (resolved dynamically, so test runners capture it).
out = Console()
#: The one stderr printer (warnings and errors).
err = Console(stderr=True)


def line(text: str | Text = "", *, style: str | None = None) -> None:
    """Print one verbatim line (no markup, no re-wrapping, no auto-highlight).

    ``highlight=False`` matters on a TTY: rich's default highlighter would
    recolour numbers *inside* tokens (``ccna-vlan-001`` gets its digits
    split out), so styling stays exactly what this layer specifies.
    """
    out.print(text, style=style, markup=False, soft_wrap=True, highlight=False)


def rule(char: str = RULE_CHARACTER, *, width: int | None = None) -> None:
    """Print a static dividing line spanning the terminal (capped at 80)."""
    span = out.width if width is None else width
    line(char * max(min(span, MAX_RULE_WIDTH), 0))


def fit_rule(*samples: str, char: str = RULE_CHARACTER) -> None:
    """Print a dividing line sized to the longest of ``samples``.

    The dynamic counterpart of :func:`rule`: the line frames content of
    varying length instead of assuming a fixed span (Argenta's
    ``DynamicDividingLine``). Width is clamped to ``MIN_RULE_WIDTH``…
    ``MAX_RULE_WIDTH``.
    """
    longest = max((len(sample) for sample in samples), default=MIN_RULE_WIDTH)
    line(char * max(min(longest, MAX_RULE_WIDTH), MIN_RULE_WIDTH))


def header(title: str) -> None:
    """Print a section title followed by a full-width dividing line."""
    line(title, style="bold")
    rule()


def info(message: str) -> None:
    """Neutral system message (stdout, cyan)."""
    out.print(message, style="cyan", markup=False, soft_wrap=True, highlight=False)


def success(message: str) -> None:
    """Positive system message (stdout, green)."""
    out.print(message, style="green", markup=False, soft_wrap=True, highlight=False)


def warning(message: str) -> None:
    """System warning (stderr, yellow)."""
    err.print(message, style="yellow", markup=False, soft_wrap=True, highlight=False)


def error(message: str) -> None:
    """System error (stderr, red) — always prefixed ``Error:``."""
    err.print(
        f"Error: {message}",
        style="bold red",
        markup=False,
        soft_wrap=True,
        highlight=False,
    )


def hint(label: str, value: str) -> None:
    """Dim bold label plus its value, e.g. ``Resume with: netlab resume …``."""
    out.print(
        Text.assemble((label, "bold dim"), f": {value}"),
        soft_wrap=True,
        highlight=False,
    )


def fail(message: str) -> NoReturn:
    """Render a system error and exit with status 1.

    The single error handler of the CLI layer: commands report domain
    failures through it instead of each growing their own red-message and
    exit-code boilerplate.
    """
    error(message)
    raise typer.Exit(code=1)


def difficulty_style(difficulty: str) -> str:
    """Rich style for a difficulty tag; unstyled levels are white."""
    return {
        "beginner": "green",
        "intermediate": "yellow",
        "advanced": "red",
        "troubleshooting": "magenta",
    }.get(difficulty, "white")


def banner(*lines: str) -> None:
    """Print a session welcome block framed by dynamic dividing lines.

    ``lines`` are rendered bold-first: the first line is the title, the rest
    supporting detail (Argenta's ``initial_message`` + startup messages).
    """
    fit_rule(*lines)
    for index, text in enumerate(lines):
        line(text, style="bold" if index == 0 else None)
    fit_rule(*lines)


def farewell(scenario_id: str) -> None:
    """Print the session goodbye with the resume hint (Argenta's
    ``farewell_message``).

    The wording states that progress was *saved* — call this only after the
    session state has actually been persisted, so the confirmation is never
    a lie. The resume hint names the persistence command, so a student
    leaving a session knows exactly how to come back."""
    line()
    line("Session ended — progress saved.", style="bold")
    hint("Resume with", f"netlab resume {scenario_id}")


__all__ = [
    "MAX_RULE_WIDTH",
    "MIN_RULE_WIDTH",
    "RULE_CHARACTER",
    "banner",
    "difficulty_style",
    "error",
    "fail",
    "farewell",
    "fit_rule",
    "header",
    "hint",
    "info",
    "line",
    "out",
    "err",
    "rule",
    "success",
    "warning",
]
