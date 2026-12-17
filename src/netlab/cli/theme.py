"""The colours of the full-screen interface.

Cyan to green is the logo, and marks what is active: the panel you type in, the
selection and the keys. Green, yellow and red say how something went or whether
a cable works. Everything else stays in the greys between.

It imports Textual, which is slow to load: import it only when it is used.
"""

from __future__ import annotations

from rich.terminal_theme import TerminalTheme
from textual.app import App
from textual.theme import Theme

CYAN, GREEN = (34, 211, 238), (74, 222, 128)  # the two ends of the logo
_BACKGROUND, _TEXT = (11, 17, 26), (211, 220, 232)


def _hex(colour: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*colour)


_LINE = "#2c3b50"  # frames and scrollbars
_MUTED = "#8496ad"

THEME = Theme(
    name="netlab",
    primary=_hex(CYAN),
    success=_hex(GREEN),
    accent=_hex(CYAN),
    warning="#fbbf24",
    error="#f87171",
    foreground=_hex(_TEXT),
    background=_hex(_BACKGROUND),
    surface="#101927",
    panel="#152131",
    variables={
        "line": _LINE,
        "muted": _MUTED,
        "footer-key-foreground": _hex(CYAN),
        "footer-description-foreground": _MUTED,
        "scrollbar": _LINE,
        "scrollbar-hover": "#3d5069",
        "scrollbar-active": _hex(CYAN),
        "scrollbar-background": _hex(_BACKGROUND),
        "scrollbar-background-hover": _hex(_BACKGROUND),
        "scrollbar-background-active": _hex(_BACKGROUND),
        "scrollbar-corner-color": _hex(_BACKGROUND),
    },
)

# What "green" or "bright_black" in the shared panels looks like on these screens.
_NAMED = TerminalTheme(
    _BACKGROUND,
    _TEXT,
    [
        _BACKGROUND, (248, 113, 113), GREEN, (251, 191, 36),
        (96, 139, 196), (167, 139, 250), CYAN, _TEXT,
    ],
    [
        (61, 80, 105), (252, 165, 165), (134, 239, 172), (253, 224, 71),
        (147, 183, 232), (196, 181, 253), (103, 232, 249), (255, 255, 255),
    ],
)


def apply(app: App) -> None:
    """Give ``app`` the colours of NetLab. Call it before the app runs."""
    app.register_theme(THEME)
    app.theme = THEME.name
    app.ansi_theme_dark = _NAMED


__all__ = ["CYAN", "GREEN", "THEME", "apply"]
