"""IOS CLI session: mode state machine and command dispatch (doc §11).

The session owns the configuration-mode state machine. Commands are validated
against the current mode by the registry; transition commands move between
modes, and the prompt always reflects the current context. Command handlers
live in :mod:`netlab.ios.commands` as mixins and mutate the authoritative
network state only through the domain models.
"""

from __future__ import annotations

import os
import pickle
import shutil
import sys
import termios
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from netlab.core.command import Command
from netlab.core.enums import ConfigMode, DeviceType
from netlab.core.errors import (
    CommandError,
    DomainError,
    IncompleteCommandError,
    InvalidInputError,
    InvalidInterfaceError,
    UnknownDeviceError,
    UnknownInterfaceError,
)
from netlab.devices.acl import AclEntry
from netlab.devices.base import Device
from netlab.devices.host import Host
from netlab.devices.interface import Interface
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.ios.arp_inspection import ArpInspectionMixin
from netlab.ios.commands import (
    DeviceConfigMixin,
    HostConfigMixin,
    RouterConfigMixin,
    SwitchConfigMixin,
    build_registry,
)
from netlab.ios.dhcp import DhcpClientMixin, DhcpConfigMixin
from netlab.ios.dhcp_snooping import DhcpSnoopingMixin
from netlab.ios.discovery import DiscoveryMixin
from netlab.ios.errors import render_error
from netlab.ios.etherchannel import EtherChannelMixin
from netlab.ios.hsrp import HsrpMixin
from netlab.ios.ipv6 import Ipv6Mixin, ping6
from netlab.ios.management import ManagementMixin
from netlab.ios.monitoring import MonitoringMixin
from netlab.ios.nat import NatConfigMixin
from netlab.ios.ospf import OspfConfigMixin
from netlab.ios.parser import CommandRegistry
from netlab.ios.port_security import PortSecurityMixin
from netlab.ios.stp import SpanningTreeMixin
from netlab.ios.transitions import SessionExit, exit_target, prompt_for
from netlab.network.reachability import Traffic, remember_translations
from netlab.network.state import NetworkState
from netlab.scenarios.schema import Scenario
from netlab.verification.ping import ping, ssh, telnet
from netlab.verification.show import show_interfaces_trunk, show_vlan_brief
from netlab.verification.show_ip import (
    show_access_lists,
    show_interfaces,
    show_ip_interface_brief,
    show_ip_route,
    show_running_config,
    show_startup_config,
)

if TYPE_CHECKING:  # grading is imported only when a lab is assessed
    from netlab.grading.models import Assessment


class _InputMode(Enum):
    """Whether the console is reading from a TTY or a pipe."""

    TTY = "tty"
    PIPE = "pipe"


@dataclass(frozen=True)
class HistoryEntry:
    """One executed command, recorded for later analytics (doc §34)."""

    timestamp: datetime
    raw: str
    mode: ConfigMode
    ok: bool
    error: str | None = None


_CONFIG_MODES = (
    ConfigMode.GLOBAL_CONFIG,
    ConfigMode.INTERFACE_CONFIG,
    ConfigMode.VLAN_CONFIG,
    ConfigMode.STANDARD_ACL_CONFIG,
    ConfigMode.EXTENDED_ACL_CONFIG,
    ConfigMode.DHCP_CONFIG,
    ConfigMode.ROUTER_CONFIG,
    ConfigMode.LINE_CONFIG,
)
_ACL_MODES = (ConfigMode.STANDARD_ACL_CONFIG, ConfigMode.EXTENDED_ACL_CONFIG)

HISTORY_BUFFER_SIZE = 100
"""Maximum number of retained history entries (bounded memory, doc §34)."""


class _EditorState(StrEnum):
    """States of the minimal line editor."""

    EDIT = "edit"  # normal command composition
    COMPLETE = "complete"  # line is ready for execution


class _TerminalEditor:
    """Prompt-aware, wrap-aware line editor backed by a file object.

    Rendering model (inline terminal stream): the session writes the prompt at
    column 0 and the editor owns everything after it on the current line. The
    editor re-renders the *whole line* anchored at the prompt — never relative
    to previous commands — and output mode stays cooked, so repeated commands
    can never accumulate horizontal offset.

    Input is raw (per-key reads, no echo); the editor echoes keys itself.
    Lines longer than the terminal width wrap with a continuation indent equal
    to the prompt width (readline-style); the indent is local to the command
    being edited and never leaks into the transcript.

    History traversal (session-scoped, in-memory only):

    - ``Up`` moves to the previous entry, ``Down`` to the next. With a
      non-empty input buffer, traversal is prefix-filtered (similar-command
      recall); an empty buffer traverses the full chronological history.
    - Moving past the newest (matching) entry restores the buffer as it was
      before traversal began (empty unless a prefix was in use).
    - Traversal never executes a command; editing a recalled line never
      mutates the stored entry; duplicate submissions are retained (IOS-like).
    """

    def __init__(
        self, stdin: Any, history: Sequence[str], stdout: Any = None, prompt: str = ""
    ) -> None:
        self.stdin = stdin
        self.stdout = stdout or sys.stdout
        self.history = history  # written to by the session, read by the editor
        self.prompt = prompt
        # Adds colour when the prompt is written. Cursor arithmetic always uses
        # the plain prompt, so this must not change the visible text.
        self.style_prompt: Callable[[str], str] = str
        self.state = _EditorState.EDIT
        self.text = ""
        self.cursor = 0
        self.eof_requested = False  # Ctrl-C / Ctrl-D on an empty line
        # Traversal state; None means "sitting on the fresh input line".
        self.history_index: int | None = None
        self.search_prefix: str | None = None
        self.draft = ""
        # Visual cursor position within the rendered line (row 0 = prompt row).
        self._vis_row = 0
        self._vis_col = len(prompt)
        self._render_rows = 1

    # -- public -------------------------------------------------------------

    def process(self, ch: str) -> None:
        """Feed one decoded key into the editor."""
        if self.state is _EditorState.COMPLETE:
            return

        if ch in ("\x0d", "\x0a"):  # Enter submits the current buffer
            self.stdout.write("\n")
            self.stdout.flush()
            self.state = _EditorState.COMPLETE
            return

        if ch in ("\x03", "\x04"):  # Ctrl-C / Ctrl-D
            if not self.text:
                # On an empty line both act like EOF and end the session.
                self.eof_requested = True
                self.state = _EditorState.COMPLETE
                return
            if ch == "\x03":
                self._abort_line()  # abandon the buffer; it never executes
            else:
                self._delete_under_cursor()  # Ctrl-D deletes under the cursor
            return

        if ch in ("\x01", "\x05"):  # Ctrl-A / Ctrl-E -> start / end of line
            self.cursor = 0 if ch == "\x01" else len(self.text)
            self._place_cursor()
            return

        if ch == "\x0b":  # Ctrl-K -> kill to end of line
            self.text = self.text[: self.cursor]
            self._redraw()
            return

        if ch == "\x15":  # Ctrl-U -> kill whole line
            self.text = ""
            self.cursor = 0
            self._redraw()
            return

        if ch == "\x17":  # Ctrl-W -> delete previous word
            self.text = self._delete_word(self.text, self.cursor)
            self._redraw()
            return

        if len(ch) == 1 and ord(ch) < 32:
            # Ignored control keys (Ctrl-L, Ctrl-S, Ctrl-Q, ...).
            return

        if len(ch) == 1:
            if ord(ch) == 127 or ord(ch) == 8:  # BS / DEL
                self._backspace()
            else:
                self._insert(ch)
            return

        # Sequential-escape sequences (arrows, Home, End, ...)
        if ch.startswith("\x1b"):
            self._handle_escape(ch)

    # -- internal -----------------------------------------------------------

    def _insert(self, ch: str) -> None:
        at_end = self.cursor == len(self.text)
        self.text = self.text[: self.cursor] + ch + self.text[self.cursor :]
        self.cursor += 1
        if not at_end:
            self._redraw()  # a mid-line insert shifts the tail: re-render
            return
        # Fast path: echo the key and keep the cursor on our wrap grid.
        self.stdout.write(ch)
        self.stdout.flush()
        self._settle_after_write()

    def _settle_after_write(self) -> None:
        """Pre-empt terminal auto-wrap after an echoed key.

        When the key filled the row's last cell the terminal enters
        pending-wrap; writing the continuation indent now keeps the cursor on
        our own wrap grid instead of letting it drop to column 0.
        """
        logical = len(self.prompt) + self.cursor
        _row, col = self._cell(logical)
        if col == len(self.prompt) and logical > len(self.prompt):
            self.stdout.write("\n" + " " * len(self.prompt))
            self.stdout.flush()
        self._vis_row, self._vis_col = self._cell(logical)

    def _backspace(self) -> None:
        if self.cursor > 0:
            self.text = self.text[: self.cursor - 1] + self.text[self.cursor :]
            self.cursor -= 1
            self._redraw()

    def _delete_under_cursor(self) -> None:
        if self.cursor < len(self.text):
            self.text = self.text[: self.cursor] + self.text[self.cursor + 1 :]
            self._redraw()

    def _abort_line(self) -> None:
        """Ctrl-C on a non-empty line: abandon the buffer, show a fresh prompt.

        The pending command is never executed (IOS ``^C`` behaviour) and any
        traversal state is dropped with it.
        """
        self._redraw()  # clear any stale wrapped rows first
        self.stdout.write("^C\n")
        self.text = ""
        self.cursor = 0
        self.history_index = None
        self.search_prefix = None
        self.draft = ""
        self.stdout.write(self.style_prompt(self.prompt))
        self.stdout.flush()
        self._vis_row, self._vis_col = 0, len(self.prompt)
        self._render_rows = 1

    def _delete_word(self, text: str, cursor: int) -> str:
        # Scan backwards from cursor to find the start of the previous word.
        i = cursor
        while i > 0 and text[i - 1] in " \t":
            i -= 1
        while i > 0 and text[i - 1] not in " \t":
            i -= 1
        return text[:i] + text[cursor:]

    # -- rendering ---------------------------------------------------------------

    def _width(self) -> int:
        """Current terminal width (queried per render so resizes are honoured)."""
        return max(shutil.get_terminal_size().columns, 1)

    def _cap(self) -> int:
        """Text capacity of one wrapped row (continuations are prompt-indented)."""
        return max(self._width() - len(self.prompt), 1)

    def _cell(self, logical: int) -> tuple[int, int]:
        """Map a logical column (prompt + text offset) to a (row, col) cell.

        Row 0 holds the prompt plus the first ``width - len(prompt)`` text
        characters; every continuation row is indented by the prompt width.
        """
        width = self._width()
        prompt_len = len(self.prompt)
        if logical < width:
            return (0, logical)
        offset = logical - width
        return (
            1 + offset // max(width - prompt_len, 1),
            prompt_len + offset % max(width - prompt_len, 1),
        )

    def _compose(self) -> str:
        """The rendered line: prompt + text with continuation indents.

        Wrap points get an explicit newline plus prompt-width indent, and a
        row-filling render is followed by the indent proactively so the
        terminal never auto-wraps to column 0 behind our back.
        """
        prompt_len = len(self.prompt)
        cap = self._cap()
        chunks = [self.text[i : i + cap] for i in range(0, len(self.text), cap)] or [""]
        parts = [self.style_prompt(self.prompt), chunks[0]]
        for chunk in chunks[1:]:
            parts.append("\n" + " " * prompt_len + chunk)
        end = prompt_len + len(self.text)
        if end >= self._width() and (end - self._width()) % cap == 0:
            parts.append("\n" + " " * prompt_len)
        return "".join(parts)

    def _redraw(self) -> None:
        """Re-render the whole input line, anchored at the prompt.

        Walks the cursor back to the first row of the line, erases the line
        and every stale wrapped row below it, rewrites prompt + buffer, then
        positions the cursor. This keeps editing and history recall from
        corrupting the prompt or the transcript.
        """
        if self._vis_row > 0:
            # Walk the cursor back up to the first row of this line, then
            # erase it and every stale wrapped row below it.
            self.stdout.write(f"\x1b[{self._vis_row}A")
        self.stdout.write("\r\x1b[J")
        self.stdout.write(self._compose())
        # _compose leaves the terminal cursor exactly at the cell of the
        # line's end, so tracking syncs there before the delta move.
        row, col = self._cell(len(self.prompt) + len(self.text))
        self._render_rows = row + 1
        self._vis_row, self._vis_col = row, col
        self._place_cursor()
        self.stdout.flush()

    def _sync_after_prompt(self) -> None:
        """Re-anchor cursor tracking after the session rendered a new prompt.

        The prompt can change length between lines (mode transitions), so the
        editor re-reads it at the start of every line.
        """
        self._vis_row = 0
        self._vis_col = len(self.prompt)
        self._render_rows = 1

    def _place_cursor(self) -> None:
        """Move the terminal cursor to the cell for ``self.cursor``."""
        target_row, target_col = self._cell(len(self.prompt) + self.cursor)
        d_row = target_row - self._vis_row
        d_col = target_col - self._vis_col
        if d_row < 0:
            self.stdout.write(f"\x1b[{-d_row}A")
        elif d_row > 0:
            self.stdout.write(f"\x1b[{d_row}B")
        if d_col < 0:
            self.stdout.write(f"\x1b[{-d_col}D")
        elif d_col > 0:
            self.stdout.write(f"\x1b[{d_col}C")
        self._vis_row, self._vis_col = target_row, target_col
        self.stdout.flush()

    def _handle_escape(self, ch: str) -> None:
        """Handle ESC-prefixed sequences: arrows, Home, End, and other edits."""
        if ch == "\x1b":
            # Lone ESC: compose prefix for the next key (written to stdout,
            # never to the input object).
            self.stdout.write("\x1b")
            self.stdout.flush()
            return

        # ESC [ <letter> -> arrow keys
        if ch.startswith("\x1b["):
            key = ch[2] if len(ch) > 2 else ""
            if key == "A":  # Up -> previous (prefix-matching) history entry
                self._browse_history(-1)
            elif key == "B":  # Down -> next history entry / back to the draft
                self._browse_history(1)
            elif key == "C":  # Right -> move cursor right
                if self.cursor < len(self.text):
                    self.cursor += 1
                    self._place_cursor()
            elif key == "D":  # Left -> move cursor left
                if self.cursor > 0:
                    self.cursor -= 1
                    self._place_cursor()
            return

        # ESC O <letter> -> Home / End on terminals that send SS3
        if ch.startswith("\x1bO"):
            key = ch[2] if len(ch) > 2 else ""
            if key == "H":  # Home
                self.cursor = 0
                self._place_cursor()
            elif key == "F":  # End
                self.cursor = len(self.text)
                self._place_cursor()

    # -- key input ------------------------------------------------------------

    def read_key(self) -> str:
        """Read one key, decoding ANSI escape sequences (arrows, Home, End)."""
        ch = self.stdin.read(1)
        if not ch:
            return "\x04"  # EOF -> treat as Ctrl-D
        if ch == "\x1b":  # ESC -> start of an escape sequence
            ch2 = self.stdin.read(1)
            if ch2 == "[":
                ch3 = self.stdin.read(1)
                if ch3 in ("A", "B", "C", "D"):
                    return f"\x1b[{ch3}"
                # Anything else after ESC [ (function keys etc.): pass through
                return f"\x1b[{ch3}" if ch3 else "\x1b["
            if ch2 == "O":
                ch3 = self.stdin.read(1)
                return f"\x1bO{ch3}" if ch3 else "\x1bO"
            return ch + ch2
        return ch

    # -- history ------------------------------------------------------------

    def _browse_history(self, delta: int) -> None:
        """Move through the session's command buffer.

        ``delta`` < 0 means "up/older", ``delta`` > 0 means "down/newer".
        With a non-empty input buffer, only entries that start with it are
        recalled (similar-command recall); an empty buffer traverses the full
        chronological history. Moving past the newest (matching) entry
        restores the buffer as it was before traversal began.
        """
        if delta < 0:  # Up
            if self.history_index is None:
                self.history_index = len(self.history)
                self.search_prefix = self.text
                self.draft = self.text
            for index in range(self.history_index - 1, -1, -1):
                entry = self.history[index]
                if entry.startswith(self.search_prefix or ""):
                    self.history_index = index
                    self._recall(entry)
                    return
            return  # no older match: stay on the current entry
        # Down
        if self.history_index is None:
            return  # not browsing; nothing newer exists
        for index in range(self.history_index + 1, len(self.history)):
            entry = self.history[index]
            if entry.startswith(self.search_prefix or ""):
                self.history_index = index
                self._recall(entry)
                return
        # Past the newest (matching) entry: restore the pre-traversal buffer.
        self.history_index = None
        self.search_prefix = None
        self._recall(self.draft)

    def _recall(self, text: str) -> None:
        """Load ``text`` into the buffer.

        The entry is copied — editing the line afterwards never modifies the
        stored history, and recalling never executes anything.
        """
        self.text = text
        self.cursor = len(text)
        self._redraw()

    def reset(self) -> None:
        """Clear the current line and prepare for a fresh command."""
        self.text = ""
        self.cursor = 0
        self.history_index = None
        self.search_prefix = None
        self.draft = ""
        self.eof_requested = False
        self._vis_row = 0
        self._vis_col = len(self.prompt)
        self._render_rows = 1
        self.state = _EditorState.EDIT

    def get_text(self) -> str:
        return self.text


class CliSession(
    DeviceConfigMixin,
    SwitchConfigMixin,
    SpanningTreeMixin,
    EtherChannelMixin,
    PortSecurityMixin,
    ManagementMixin,
    DiscoveryMixin,
    MonitoringMixin,
    Ipv6Mixin,
    HsrpMixin,
    DhcpSnoopingMixin,
    ArpInspectionMixin,
    RouterConfigMixin,
    DhcpConfigMixin,
    OspfConfigMixin,
    NatConfigMixin,
    HostConfigMixin,
    DhcpClientMixin,
):
    """An interactive IOS-like session attached to one device.

    The session never executes student input as anything other than parsed
    :class:`Command` objects dispatched to their handlers.

    Input is read line-by-line with a tiny line editor that supports:

    - cursor movement inside the current line (left/right arrows)
    - buffer traversal (up/down arrows) through the command history
    - vi-insert-mode helpers: ``Home`` / ``End`` (beginning / end of line)
    - ``Backspace`` to delete the character before the cursor
    - ``Delete`` to delete the character under the cursor
    - ``Ctrl-A`` / ``Ctrl-E`` / ``Ctrl-K`` / ``Ctrl-U`` / ``Ctrl-W``
      for quick editing shortcuts

    Everything is drawn in raw terminal mode so that the kitty-style
    terminal stays responsive while the user is composing a command.
    """

    def __init__(
        self,
        state: NetworkState,
        hostname: str,
        registry: CommandRegistry | None = None,
        scenario: Scenario | None = None,
        render_report: Callable[[Assessment, bool], str] | None = None,
        on_assess: Callable[[Assessment, bool], None] | None = None,
        on_ping: Callable[[str, str], None] | None = None,
    ) -> None:
        self._state = state
        self._on_ping = on_ping  # told the device that pings and the address
        self._scenario = scenario
        self._render_report = render_report
        self._on_assess = on_assess
        self._device: Device = state.device(hostname)
        self.registry = registry or build_registry(self._device.device_type)
        self.mode = ConfigMode.USER_EXEC
        self._context: str | int | None = None
        # Where each other device was left: node_id -> (mode, context).
        self._left_at: dict[str, tuple[ConfigMode, str | int | None]] = {}
        self.history: deque[HistoryEntry] = deque(maxlen=HISTORY_BUFFER_SIZE)
        self.session: CliSession = self  # bound reference used by the mixins
        self._handlers: dict[str, Callable[[object], str]] = self._build_handlers()
        self._stdin = sys.stdin
        self._input_mode = _InputMode.PIPE
        self._terminal_editor: _TerminalEditor | None = None
        # In-memory traversal buffer for ↑/↓ (session-scoped, never persisted).
        # Bounded like the analytics history so long sessions cannot grow it.
        self._buffer: deque[str] = deque(maxlen=HISTORY_BUFFER_SIZE)

    # --- Introspection -------------------------------------------------------

    @property
    def state(self) -> NetworkState:
        return self._state

    @property
    def device(self) -> Device:
        return self._device

    @property
    def hostname(self) -> str:
        return self._device.hostname

    @property
    def context(self) -> str | int | None:
        """Current sub-mode context (canonical interface name or VLAN id)."""
        return self._context

    # --- Terminal raw mode ---------------------------------------------------

    def prompt(self) -> str:
        """The IOS-style prompt reflecting the current mode."""
        prompt = prompt_for(self.mode, self._device.hostname)
        if isinstance(self._context, tuple):
            return prompt.replace("(config-if)", "(config-if-range)")
        return prompt

    def _enable_raw_mode(self) -> None:
        """Raw *input*, cooked output: the terminal layout contract.

        Input flags mirror ``tty.setraw`` (per-key reads, no echo — the editor
        echoes keys itself). Output post-processing (``OPOST``/``ONLCR``) is
        deliberately preserved so every ``\\n`` the session writes still
        returns the carriage. Disabling it was the root cause of progressive
        horizontal drift: in full raw mode each prompt/output line started
        where the previous line ended instead of at column 0.
        """
        if sys.platform == "win32":
            # Windows: minimal support is not worth the complexity in stage 6.
            # The pipe-based code path is used instead.
            return
        fd = sys.stdin.fileno()
        self._old_termios = termios.tcgetattr(fd)
        attrs = termios.tcgetattr(fd)
        try:
            iflag, lflag, cc = 0, 3, 6
            attrs[iflag] &= ~(
                termios.BRKINT
                | termios.ICRNL
                | termios.INPCK
                | termios.ISTRIP
                | termios.IXON
            )
            attrs[lflag] &= ~(
                termios.ECHO | termios.ICANON | termios.IEXTEN | termios.ISIG
            )
            attrs[cc][termios.VMIN] = 1
            attrs[cc][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSAFLUSH, attrs)
        except Exception:
            termios.tcsetattr(fd, termios.TCSAFLUSH, self._old_termios)
            raise

    def _disable_raw_mode(self) -> None:
        """Restore the terminal to its previous state."""
        if sys.platform == "win32":
            return
        try:
            termios.tcsetattr(
                sys.stdin.fileno(), termios.TCSAFLUSH, self._old_termios
            )
        except Exception:
            pass

    # --- Line editor ---------------------------------------------------------

    def _read_line(self, prompt: str) -> tuple[str, bool]:
        """Read one line with the line editor; return ``(text, eof_requested)``.

        ``prompt`` is the already-rendered prompt for this line; the editor
        needs it to anchor redraws (history recall, line editing) at the same
        column the session wrote it to. ``\r`` is accepted for Enter so any
        terminal that returns CR works identically to the pipe code path.
        ``eof_requested`` is ``True`` when the line ended by Ctrl-C/Ctrl-D on
        an empty buffer — it must be captured *before* the editor resets.
        """
        if self._terminal_editor is None:
            self._terminal_editor = _TerminalEditor(
                self._stdin, self._buffer, sys.stdout, prompt
            )
        editor = self._terminal_editor
        editor.prompt = prompt
        editor._sync_after_prompt()
        while True:
            ch = editor.read_key()
            editor.process(ch)
            if editor.state is _EditorState.COMPLETE:
                result = editor.get_text()
                eof_requested = editor.eof_requested
                editor.reset()
                return result, eof_requested

    # --- Accessors shared with the command mixins ------------------------------

    def selected_interface(self) -> Interface:
        """The interface selected by ``interface <if>`` in the current context."""
        if self.mode is not ConfigMode.INTERFACE_CONFIG or not isinstance(
            self._context, str
        ):
            raise InvalidInputError("no interface selected")
        return self._device.get_interface(self._context)

    def require_switch(self) -> Switch:
        if not isinstance(self._device, Switch):
            raise InvalidInputError("this command requires a switch")
        return self._device

    def require_router(self) -> Router:
        if not isinstance(self._device, Router):
            raise InvalidInputError("this command requires a router")
        return self._device

    def require_managed(self) -> Router | Switch:
        """A device with passwords, users and lines of its own."""
        if not isinstance(self._device, Router | Switch):
            raise InvalidInputError("this command requires a router or switch")
        return self._device

    @property
    def open_line(self) -> str:
        """``console`` or ``vty``, in line configuration."""
        assert self.mode is ConfigMode.LINE_CONFIG and isinstance(self._context, str)
        return self._context

    def require_host(self) -> Host:
        if not isinstance(self._device, Host):
            raise InvalidInputError("this command requires an end host")
        return self._device

    def default_host_interface(self) -> Interface:
        """The first host interface, used by ``ip address`` on end hosts."""
        device = self.require_host()
        if not device.interfaces:
            raise InvalidInputError(f"{device.hostname} has no interfaces")
        return next(iter(device.interfaces.values()))

    # --- Execution ------------------------------------------------------------

    def execute(self, raw: str) -> str:
        """Execute one input line and return the output (``""`` for silence).

        Command errors are rendered as IOS-style output; only infrastructure
        problems and session exit raise.
        """
        stripped = raw.strip()
        if not stripped or stripped.startswith("!"):  # "!" starts an IOS comment
            return ""
        try:
            command, argument = self._resolve(stripped)
        except CommandError as exc:
            self._record(stripped, ok=False, error=exc.message)
            return render_error(exc)
        assert command.verb in self._handlers, (
            f"no handler for {command.verb!r} in {self.mode} "
            f"(registry has {sorted(self._handlers)})"
        )
        try:
            output = self._run_atomically(
                self._handlers[command.verb], argument, command.mode
            )
        except SessionExit:
            self._record(stripped, ok=True)
            raise
        except CommandError as exc:
            if exc.position is not None:  # relative to the command after "do"
                exc.position += len(command.raw) - len(command.raw.lstrip())
            self._record(stripped, ok=False, error=exc.message)
            return render_error(exc)
        except ValidationError as exc:
            message = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                for e in exc.errors()[:2]
            )
            self._record(stripped, ok=False, error=message)
            return f"% Invalid input: {message}"
        except DomainError as exc:
            self._record(stripped, ok=False, error=exc.message)
            return f"% {exc.message}"
        self._record(stripped, ok=True)
        return output

    def _resolve(self, raw: str) -> tuple[Command, object | None]:
        """Resolve input, falling back to global commands inside a sub-mode.

        IOS accepts ``interface`` or ``vlan`` straight from another interface
        or VLAN, which is what makes a pasted configuration work. The sub-mode
        wins when both know a command; when neither does, the error that got
        further into the line is the useful one.
        """
        if self.mode in _CONFIG_MODES and raw.split()[0].lower() == "do":
            return self._resolve_do(raw)
        if self.mode in _ACL_MODES and raw.split()[0].isdecimal():
            return self._resolve_numbered_entry(raw)
        try:
            return self.registry.resolve(raw, self.mode)
        except InvalidInputError as local:
            if self.mode not in _CONFIG_MODES or self.mode is ConfigMode.GLOBAL_CONFIG:
                raise
            try:
                return self.registry.resolve(raw, ConfigMode.GLOBAL_CONFIG)
            except InvalidInputError as glob:
                if (glob.position or 0) > (local.position or 0):
                    raise
                raise local from None

    def _resolve_do(self, raw: str) -> tuple[Command, object | None]:
        """Resolve ``do <command>``: a privileged EXEC command in a config mode.

        Only commands that leave the session where it is are available. The
        word ``do`` is blanked rather than cut, so error carets still line up
        with what was typed.
        """
        rest = "  " + raw[2:]
        if not rest.strip():
            raise IncompleteCommandError("incomplete command", position=len(raw))
        command, argument = self.registry.resolve(rest, ConfigMode.PRIVILEGED_EXEC)
        if command.verb.split()[0] not in (
            "show", "copy", "ping", "telnet", "assess", "submit"
        ):
            raise InvalidInputError(
                "not available with 'do'", position=len(rest) - len(rest.lstrip())
            )
        return command, argument

    def _resolve_numbered_entry(self, raw: str) -> tuple[Command, object | None]:
        """Resolve ``15 permit ...`` in an access list.

        The number is blanked, so error carets still line up.
        """
        number = raw.split()[0]
        if not 1 <= int(number) <= 2147483647:
            raise InvalidInputError("sequence number out of range", position=0)
        rest = " " * len(number) + raw[len(number) :]
        if not rest.strip():
            raise IncompleteCommandError("incomplete command", position=len(raw))
        command, argument = self.registry.resolve(rest, self.mode)
        if not isinstance(argument, AclEntry) or command.verb == "no":
            raise InvalidInputError(
                "expected permit, deny or remark", position=len(rest) - len(rest.lstrip())
            )
        return command, argument.model_copy(update={"sequence": int(number)})

    def _run_atomically(
        self,
        handler: Callable[[object], str],
        argument: object,
        command_mode: ConfigMode,
    ) -> str:
        """Run ``handler``; if it raises, undo everything it changed.

        ``command_mode`` is the mode the command belongs to: a global command
        given in a sub-mode leaves that sub-mode first, while an EXEC command
        given with ``do`` stays in it.

        Pydantic's ``validate_assignment`` runs model validators *after* the
        new value is stored, so a rejected command would otherwise leave an
        invalid device behind — one that saves but can never be loaded. The
        device object is restored in place because the topology shares it.
        """
        # Pickled, not deep-copied: ~14x cheaper with full VLAN sets, and
        # only a failing command pays for the rebuild.
        before = pickle.dumps(self._device)
        mode, context = self.mode, self._context
        if command_mode is not mode and command_mode is ConfigMode.GLOBAL_CONFIG:
            self.mode, self._context = command_mode, None
        try:
            return self._run_on_range(handler, argument, command_mode)
        except SessionExit:
            raise
        except Exception:
            self._device.__dict__.clear()
            self._device.__dict__.update(pickle.loads(before).__dict__)
            self.mode, self._context = mode, context
            raise

    def _run_on_range(
        self, handler: Callable[[object], str], argument: object, command_mode: ConfigMode
    ) -> str:
        """After ``interface range``, run an interface command on every interface in it."""
        names = self._context
        transition = handler in (self._cmd_exit, self._cmd_end, self._cmd_connect)
        if not isinstance(names, tuple) or command_mode is not ConfigMode.INTERFACE_CONFIG:
            return self._run_on_channel(handler, argument)
        if transition or handler == self._cmd_help:
            return handler(argument)
        outputs: list[str] = []
        for name in names:
            self._context = name
            output = self._run_on_channel(handler, argument)
            if output and output not in outputs:
                outputs.append(output)
        self._context = names
        return "\n".join(outputs)

    def _run_on_channel(self, handler: Callable[[object], str], argument: object) -> str:
        """Run ``handler``; what it changes on a port-channel reaches the members."""
        switch = self._device
        if not isinstance(switch, Switch) or not isinstance(self._context, str):
            return handler(argument)
        if self.mode is not ConfigMode.INTERFACE_CONFIG:
            return handler(argument)
        interface = self.selected_interface()
        if interface.channel_number is None:
            return handler(argument)
        before = switch.shared_settings(interface)
        output = handler(argument)
        switch.pass_on(interface, before)
        return output

    def _record(self, raw: str, *, ok: bool, error: str | None = None) -> None:
        self.history.append(
            HistoryEntry(
                timestamp=datetime.now(UTC), raw=raw, mode=self.mode, ok=ok, error=error
            )
        )
        while len(self.history) > HISTORY_BUFFER_SIZE:
            self.history.popleft()
        if ok:
            self._buffer.append(raw.strip())

    # --- Transition and structural handlers -----------------------------------

    def _cmd_enable(self, _argument: object) -> str:
        """Enter privileged EXEC from user EXEC."""
        self.mode = ConfigMode.PRIVILEGED_EXEC
        return ""

    def _cmd_disable(self, _argument: object) -> str:
        """Return to user EXEC from privileged EXEC."""
        self.mode = ConfigMode.USER_EXEC
        return ""

    def _cmd_configure_terminal(self, _argument: object) -> str:
        """Enter global configuration mode from privileged EXEC."""
        self.mode = ConfigMode.GLOBAL_CONFIG
        return ""

    def _cmd_exit(self, _argument: object) -> str:
        """Leave the current mode, or exit the session from user EXEC."""
        if self.mode is ConfigMode.USER_EXEC:
            raise SessionExit()
        self.mode = exit_target(self.mode)
        self._context = None
        return ""

    def _cmd_end(self, _argument: object) -> str:
        """Return to privileged EXEC from any configuration mode."""
        self.mode = ConfigMode.PRIVILEGED_EXEC
        self._context = None
        return ""

    def _cmd_connect(self, argument: object) -> str:
        """Attach this session to another device, or list the devices.

        Each device keeps its own mode, as real consoles do when the cable is
        moved. Devices are named by ``node_id``, which ``hostname`` never
        changes.
        """
        devices = self._state.topology.devices
        if argument is None:
            return self._device_list()
        wanted = str(argument)
        node_id = next((n for n in devices if n.lower() == wanted.lower()), None)
        if node_id is None:
            raise UnknownDeviceError(
                f"unknown device {wanted!r} (devices: {', '.join(devices)})"
            )
        self._left_at[self._device.node_id] = (self.mode, self._context)
        self._device = devices[node_id]
        self.registry = build_registry(self._device.device_type)
        self._handlers = self._build_handlers()
        self.mode, self._context = self._left_at.get(
            node_id, (ConfigMode.USER_EXEC, None)
        )
        return f"Connected to {node_id}."

    def _device_list(self) -> str:
        devices = self._state.topology.devices
        width = max(len(node_id) for node_id in devices)
        lines = []
        for node_id, device in devices.items():
            text = f"{node_id:<{width}}  {device.device_type.value}"
            if device.hostname != node_id:
                text += f"  hostname {device.hostname}"
            if device is self._device:
                text += "  (connected)"
            lines.append(text)
        return "\n".join([*lines, "", "Switch with: connect <device>"])

    def _cmd_hostname(self, argument: object) -> str:
        self._device.hostname = str(argument)  # validated by the parser
        return ""

    def _cmd_interface(self, argument: object) -> str:
        if isinstance(argument, tuple):
            return self._cmd_interface_range(argument)
        canonical = str(argument)
        try:
            self._device.get_interface(canonical)
        except UnknownInterfaceError:
            self._create_interface(canonical)
        self._context = canonical
        self.mode = ConfigMode.INTERFACE_CONFIG
        return ""

    def _cmd_interface_range(self, argument: object) -> str:
        names = tuple(argument)  # type: ignore[call-overload]
        for name in names:
            try:
                self._device.get_interface(name)
            except UnknownInterfaceError:
                if not name.startswith(("Vlan", "Loopback")):
                    raise InvalidInterfaceError(f"{name} does not exist") from None
                self._create_interface(name)
        self._context = names
        self.mode = ConfigMode.INTERFACE_CONFIG
        return ""

    def _cmd_vlan(self, argument: object) -> str:
        vlan_id = int(argument)  # type: ignore[arg-type]
        switch = self.require_switch()
        if vlan_id not in switch.vlans:
            switch.create_vlan(vlan_id)
        self._context = vlan_id
        self.mode = ConfigMode.VLAN_CONFIG
        return ""

    def _cmd_no_vlan(self, argument: object) -> str:
        self.require_switch().delete_vlan(int(argument))  # type: ignore[arg-type]
        return ""

    def _cmd_name(self, argument: object) -> str:
        vlan_id = self._context
        if not isinstance(vlan_id, int):
            raise InvalidInputError("no VLAN selected")
        self.require_switch().set_vlan_name(vlan_id, str(argument))
        return ""

    def _cmd_show(self, argument: object) -> str:
        """``show`` by itself is incomplete in IOS — it needs a subcommand.

        Incomplete input renders as ``% Incomplete command.`` (the shared
        ``IncompleteCommandError``), not as invalid input — the command
        reference documents both formats and this is not a bad token.
        """
        raise IncompleteCommandError("incomplete command")

    def _cmd_help(self, _argument: object) -> str:
        lines = []
        for spec in self.registry.specs_for(self.mode):
            text = spec.name
            if spec.argument:
                text = f"{text} {spec.argument}"
            if spec.description:
                text = f"{text:38} {spec.description}"
            lines.append(text)
        return "\n".join(lines)

    # --- Verification handlers (rendered from state, never hard-coded) --------

    def _cmd_show_vlan_brief(self, _argument: object) -> str:
        return show_vlan_brief(self._state, self._device)

    def _cmd_ping(self, argument: object) -> str:
        if ":" in str(argument):
            return ping6(self._state, self._device, str(argument))
        remember_translations(self._state, self._device.node_id, str(argument))
        if self._on_ping is not None:
            self._on_ping(self._device.node_id, str(argument))
        return ping(self._state, self._device, str(argument))

    def _cmd_telnet(self, argument: object) -> str:
        address, port = argument  # type: ignore[misc]
        remember_translations(
            self._state, self._device.node_id, str(address), Traffic("tcp", port)
        )
        return telnet(self._state, self._device, str(address), port)

    def _cmd_ssh(self, argument: object) -> str:
        user, address = argument  # type: ignore[misc]
        remember_translations(
            self._state, self._device.node_id, str(address), Traffic("tcp", 22)
        )
        return ssh(self._state, self._device, str(address), str(user))

    def _cmd_line(self, which: object) -> str:
        self._context = str(which)
        self.mode = ConfigMode.LINE_CONFIG
        return ""

    def _cmd_ip_access_list(self, argument: object) -> str:
        kind, name = argument  # type: ignore[misc]
        self.open_access_list(kind, name)
        self._context = name
        standard = kind == "standard"
        self.mode = _ACL_MODES[0] if standard else _ACL_MODES[1]
        return ""

    def _cmd_ip_dhcp_pool(self, name: object) -> str:
        self.open_dhcp_pool(str(name))
        self._context = str(name)
        self.mode = ConfigMode.DHCP_CONFIG
        return ""

    def _cmd_router_ospf(self, process_id: object) -> str:
        self.open_ospf(int(str(process_id)))
        self._context = None
        self.mode = ConfigMode.ROUTER_CONFIG
        return ""

    def _cmd_network(self, argument: object) -> str:
        """``network`` exists in two modes."""
        if self.mode is ConfigMode.ROUTER_CONFIG:
            return self.cmd_ospf_network(argument)
        return self.cmd_pool_network(argument)

    def _cmd_no_network(self, argument: object) -> str:
        if self.mode is ConfigMode.ROUTER_CONFIG:
            return self.cmd_no_ospf_network(argument)
        return self.cmd_no_pool_network(argument)

    def _cmd_show_access_lists(self, argument: object) -> str:
        only = None if argument is None else str(argument)
        return show_access_lists(self.require_managed(), only)

    def _cmd_show_interfaces(self, argument: object) -> str:
        only = None if argument is None else str(argument)
        return show_interfaces(self._state, self._device, only)

    def _cmd_show_interfaces_trunk(self, _argument: object) -> str:
        return show_interfaces_trunk(self._state, self._device)

    def _cmd_show_ip_interface_brief(self, _argument: object) -> str:
        return show_ip_interface_brief(self._state, self._device)

    def _cmd_show_ip_route(self, _argument: object) -> str:
        return show_ip_route(self._state, self.require_router())

    def _cmd_show_running_config(self, _argument: object) -> str:
        return show_running_config(self._state, self._device)

    def _cmd_show_startup_config(self, _argument: object) -> str:
        return show_startup_config(self._state, self._device)

    def _cmd_copy_run_start(self, _argument: object) -> str:
        self._device.copy_running_to_startup()
        return "Building configuration...\n[OK]"

    def _cmd_assess(self, argument: object) -> str:
        """Grade the lab: session renders the structured assessment (doc §55).

        The session owns no grading logic — it delegates to the deterministic
        engine, which reads the authoritative state, and only renders the
        resulting :class:`Assessment`.
        """
        from netlab.grading import grade, render_assessment
        from netlab.scenarios.schema import Scenario

        scenario = self._scenario
        if scenario is None:
            raise InvalidInputError("no scenario is attached to this session")
        assert isinstance(scenario, Scenario)
        assessment = grade(scenario, self._state)
        if self._on_assess is not None:
            self._on_assess(assessment, bool(argument))
        if self._render_report is not None:
            return self._render_report(assessment, bool(argument))
        return render_assessment(assessment, hints=bool(argument))

    # --- Dispatch table ---------------------------------------------------------

    def _build_handlers(self) -> dict[str, Callable[[object], str]]:
        handlers: dict[str, Callable[[object], str]] = {
            "enable": self._cmd_enable,
            "disable": self._cmd_disable,
            "configure terminal": self._cmd_configure_terminal,
            "exit": self._cmd_exit,
            "end": self._cmd_end,
            "connect": self._cmd_connect,
            "hostname": self._cmd_hostname,
            "interface": self._cmd_interface,
            "help": self._cmd_help,
            "?": self._cmd_help,
            # Verification (available to every device)
            "ping": self._cmd_ping,
            "telnet": self._cmd_telnet,
            "ssh": self._cmd_ssh,
            "show vlan brief": self._cmd_show_vlan_brief,
            "show interfaces": self._cmd_show_interfaces,
            "show interfaces trunk": self._cmd_show_interfaces_trunk,
            "show ip interface brief": self._cmd_show_ip_interface_brief,
            "show running-config": self._cmd_show_running_config,
            "show startup-config": self._cmd_show_startup_config,
            "copy running-config startup-config": self._cmd_copy_run_start,
            "assess": self._cmd_assess,
            "submit": self._cmd_assess,  # alias: doc §27 command list
            "show": self._cmd_show,
            # Interface configuration (DeviceConfigMixin)
            "description": self.cmd_description,
            "shutdown": self.cmd_shutdown,
            "no shutdown": self.cmd_no_shutdown,
            "ip address": self.cmd_ip_address,
            "no ip address": self.cmd_no_ip_address,
            "encapsulation": self.cmd_encapsulation,
        }
        if isinstance(self._device, Router | Switch):
            handlers.update(
                {
                    "ip domain-name": self.cmd_domain_name,
                    "ip domain name": self.cmd_domain_name,
                    "no ip domain-name": self.cmd_no_domain_name,
                    "no ip domain name": self.cmd_no_domain_name,
                    "crypto key generate rsa": self.cmd_crypto_key_generate,
                    "crypto key zeroize rsa": self.cmd_crypto_key_zeroize,
                    "ip ssh version": self.cmd_ssh_version,
                    "no ip ssh version": self.cmd_no_ssh_version,
                    "username": self.cmd_username,
                    "no username": self.cmd_no_username,
                    "enable secret": self.cmd_enable_secret,
                    "no enable secret": self.cmd_no_enable_secret,
                    "enable password": self.cmd_enable_password,
                    "no enable password": self.cmd_no_enable_password,
                    "service password-encryption": self.cmd_password_encryption,
                    "cdp": self.cmd_cdp,
                    "no cdp": self.cmd_no_cdp,
                    "lldp": self.cmd_lldp,
                    "no lldp": self.cmd_no_lldp,
                    "show cdp": self.cmd_show_cdp,
                    "show lldp": self.cmd_show_lldp,
                    # NTP, syslog and SNMP
                    "ntp server": self.cmd_ntp_server,
                    "no ntp server": self.cmd_no_ntp_server,
                    "ntp master": self.cmd_ntp_master,
                    "no ntp master": self.cmd_no_ntp_master,
                    "clock timezone": self.cmd_clock_timezone,
                    "no clock timezone": self.cmd_no_clock_timezone,
                    "logging host": self.cmd_logging_host,
                    "no logging host": self.cmd_no_logging_host,
                    "logging trap": self.cmd_logging_trap,
                    "no logging trap": self.cmd_no_logging_trap,
                    "logging buffered": self.cmd_logging_buffered,
                    "no logging buffered": self.cmd_no_logging_buffered,
                    "snmp-server community": self.cmd_snmp_community,
                    "no snmp-server community": self.cmd_no_snmp_community,
                    "snmp-server location": self.cmd_snmp_location,
                    "no snmp-server location": self.cmd_no_snmp_location,
                    "snmp-server contact": self.cmd_snmp_contact,
                    "no snmp-server contact": self.cmd_no_snmp_contact,
                    "snmp-server host": self.cmd_snmp_host,
                    "no snmp-server host": self.cmd_no_snmp_host,
                    "snmp-server enable traps": self.cmd_snmp_traps,
                    "no snmp-server enable traps": self.cmd_no_snmp_traps,
                    "show ntp": self.cmd_show_ntp,
                    "show clock": self.cmd_show_clock,
                    "show logging": self.cmd_show_logging,
                    "show snmp": self.cmd_show_snmp,
                    "no service password-encryption": self.cmd_no_password_encryption,
                    "line": self._cmd_line,
                    "password": self.cmd_line_password,
                    "no password": self.cmd_no_line_password,
                    "login": self.cmd_login,
                    "no login": self.cmd_no_login,
                    "transport input": self.cmd_transport_input,
                    "access-class": self.cmd_access_class,
                    "no access-class": self.cmd_no_access_class,
                    # Access lists: on a switch only for access-class
                    "access-list": self.cmd_access_list,
                    "no access-list": self.cmd_no_access_list,
                    "ip access-list": self._cmd_ip_access_list,
                    "no ip access-list": self.cmd_no_ip_access_list,
                    "permit": self.cmd_acl_entry,
                    "deny": self.cmd_acl_entry,
                    "remark": self.cmd_acl_entry,
                    "no": self.cmd_no_acl_entry,
                    "show access-lists": self._cmd_show_access_lists,
                    "show ip access-lists": self._cmd_show_access_lists,
                    "exec-timeout": self.cmd_exec_timeout,
                    "show ip ssh": self.cmd_show_ip_ssh,
                }
            )
        if isinstance(self._device, Switch):
            handlers.update(
                {
                    "vlan": self._cmd_vlan,
                    "no vlan": self._cmd_no_vlan,
                    "name": self._cmd_name,
                    # Switchport configuration (SwitchConfigMixin)
                    "switchport mode": self.cmd_switchport_mode,
                    "switchport access vlan": self.cmd_switchport_access_vlan,
                    "switchport trunk allowed vlan": self.cmd_switchport_trunk_allowed,
                    "switchport trunk encapsulation": self.cmd_switchport_trunk_encapsulation,
                    "switchport trunk native vlan": self.cmd_switchport_trunk_native,
                    "no switchport mode": self.cmd_no_switchport_mode,
                    "no switchport access vlan": self.cmd_no_switchport_access_vlan,
                    "no switchport trunk allowed vlan": self.cmd_no_switchport_trunk_allowed,
                    "no switchport trunk encapsulation":
                        self.cmd_no_switchport_trunk_encapsulation,
                    "no switchport trunk native vlan": self.cmd_no_switchport_trunk_native,
                    # Spanning tree
                    "spanning-tree mode": self.cmd_stp_mode,
                    "no spanning-tree mode": self.cmd_no_stp_mode,
                    "spanning-tree vlan": self.cmd_stp_vlan,
                    "no spanning-tree vlan": self.cmd_no_stp_vlan,
                    "spanning-tree portfast default": self.cmd_stp_portfast_default,
                    "no spanning-tree portfast default": self.cmd_no_stp_portfast_default,
                    "spanning-tree portfast bpduguard default": self.cmd_stp_bpduguard_default,
                    "no spanning-tree portfast bpduguard default":
                        self.cmd_no_stp_bpduguard_default,
                    "spanning-tree cost": self.cmd_stp_cost,
                    "no spanning-tree cost": self.cmd_no_stp_cost,
                    "spanning-tree portfast": self.cmd_stp_portfast,
                    "no spanning-tree portfast": self.cmd_no_stp_portfast,
                    "spanning-tree bpduguard": self.cmd_stp_bpduguard,
                    "no spanning-tree bpduguard": self.cmd_no_stp_bpduguard,
                    "show spanning-tree": self.cmd_show_spanning_tree,
                    # EtherChannel
                    "channel-group": self.cmd_channel_group,
                    "no channel-group": self.cmd_no_channel_group,
                    "show mac address-table": self.cmd_show_mac_address_table,
                    "show etherchannel": self.cmd_show_etherchannel,
                    # Port security
                    "switchport port-security": self.cmd_port_security,
                    "no switchport port-security": self.cmd_no_port_security,
                    "show port-security": self.cmd_show_port_security,
                    # DHCP snooping
                    "ip dhcp snooping": self.cmd_ip_dhcp_snooping,
                    "no ip dhcp snooping": self.cmd_no_ip_dhcp_snooping,
                    "show ip dhcp snooping": self.cmd_show_dhcp_snooping,
                    # Dynamic ARP inspection
                    "ip arp inspection": self.cmd_ip_arp_inspection,
                    "ip default-gateway": self.cmd_switch_gateway,
                    "no ip default-gateway": self.cmd_no_switch_gateway,
                    "no ip arp inspection": self.cmd_no_ip_arp_inspection,
                    "show ip arp inspection": self.cmd_show_arp_inspection,
                }
            )
        if isinstance(self._device, Router):
            handlers.update(
                {
                    "ip route": self.cmd_ip_route,
                    "no ip route": self.cmd_no_ip_route,
                    "show ip route": self._cmd_show_ip_route,
                    # IPv6
                    "ipv6 unicast-routing": self.cmd_ipv6_unicast_routing,
                    "no ipv6 unicast-routing": self.cmd_no_ipv6_unicast_routing,
                    "ipv6 route": self.cmd_ipv6_route,
                    "no ipv6 route": self.cmd_no_ipv6_route,
                    "ipv6 address": self.cmd_ipv6_address,
                    "no ipv6 address": self.cmd_no_ipv6_address,
                    "ipv6 enable": self.cmd_ipv6_enable,
                    "no ipv6 enable": self.cmd_no_ipv6_enable,
                    "show ipv6 interface brief": self.cmd_show_ipv6_interface_brief,
                    "show ipv6 route": self.cmd_show_ipv6_route,
                    # HSRP
                    "standby": self.cmd_standby,
                    "no standby": self.cmd_no_standby,
                    "show standby": self.cmd_show_standby,
                    "ip access-group": self.cmd_ip_access_group,
                    "no ip access-group": self.cmd_no_ip_access_group,
                    # DHCP server and relay
                    "ip dhcp excluded-address": self.cmd_dhcp_excluded,
                    "no ip dhcp excluded-address": self.cmd_no_dhcp_excluded,
                    "ip dhcp pool": self._cmd_ip_dhcp_pool,
                    "no ip dhcp pool": self.cmd_no_dhcp_pool,
                    "network": self._cmd_network,
                    "default-router": self.cmd_pool_router,
                    "dns-server": self.cmd_pool_dns,
                    "domain-name": self.cmd_pool_domain,
                    "no network": self._cmd_no_network,
                    "no default-router": self.cmd_no_pool_router,
                    "no dns-server": self.cmd_no_pool_dns,
                    "no domain-name": self.cmd_no_pool_domain,
                    "ip helper-address": self.cmd_helper_address,
                    "no ip helper-address": self.cmd_no_helper_address,
                    "clear ip dhcp binding": self.cmd_clear_dhcp_binding,
                    "show ip dhcp binding": self.cmd_show_dhcp_binding,
                    # Address translation
                    "ip nat inside": self.cmd_nat_side_inside,
                    "ip nat outside": self.cmd_nat_side_outside,
                    "no ip nat inside": self.cmd_no_nat_side_inside,
                    "no ip nat outside": self.cmd_no_nat_side_outside,
                    "ip nat inside source static": self.cmd_nat_static,
                    "no ip nat inside source static": self.cmd_no_nat_static,
                    "ip nat inside source list": self.cmd_nat_rule,
                    "no ip nat inside source list": self.cmd_no_nat_rule,
                    "ip nat pool": self.cmd_nat_pool,
                    "no ip nat pool": self.cmd_no_nat_pool,
                    "show ip nat translations": self.cmd_show_nat_translations,
                    "show ip nat statistics": self.cmd_show_nat_statistics,
                    "clear ip nat translation": self.cmd_clear_nat,
                    # OSPF
                    "router ospf": self._cmd_router_ospf,
                    "no router ospf": self.cmd_no_router_ospf,
                    "router-id": self.cmd_router_id,
                    "no router-id": self.cmd_no_router_id,
                    "passive-interface": self.cmd_passive_interface,
                    "no passive-interface": self.cmd_no_passive_interface,
                    "default-information originate": self.cmd_default_originate,
                    "no default-information originate": self.cmd_no_default_originate,
                    "ip ospf cost": self.cmd_ospf_cost,
                    "no ip ospf cost": self.cmd_no_ospf_cost,
                    "show ip ospf neighbor": self.cmd_show_ospf_neighbor,
                    "show ip ospf interface brief": self.cmd_show_ospf_interfaces,
                    "show ip protocols": self.cmd_show_ip_protocols,
                }
            )
        if isinstance(self._device, Host):
            handlers.update(
                {
                    # End-host surface (HostConfigMixin, decision B9)
                    "ip address": self.cmd_host_ip_address,
                    "no ip address": self.cmd_host_no_ip_address,
                    "ip default-gateway": self.cmd_host_gateway,
                    "ipconfig": self.cmd_ipconfig,
                    "ipv6 address": self.cmd_host_ipv6_address,
                    "no ipv6 address": self.cmd_host_no_ipv6_address,
                    "ipv6 default-gateway": self.cmd_host_ipv6_gateway,
                }
            )
        return handlers

    # --- Helpers -------------------------------------------------------------

    def _create_interface(self, canonical: str) -> None:
        """IOS-like creation of missing interfaces on configurable devices.

        Subinterfaces require their physical parent to exist. End hosts do not
        support interface creation.
        """
        if self._device.device_type in (DeviceType.PC, DeviceType.SERVER):
            raise InvalidInterfaceError("Invalid interface type and number.")
        parent: str | None = None
        if "." in canonical:
            parent = canonical.rsplit(".", 1)[0]
            if parent not in self._device.interfaces:
                raise InvalidInterfaceError("Invalid interface type and number.")
        interface = Interface(name=canonical, parent=parent)
        if interface.name.startswith("Port-channel"):
            number = interface.name.removeprefix("Port-channel")
            valid = number.isdecimal() and 1 <= int(number) <= 48
            if not valid or not isinstance(self._device, Switch):
                raise InvalidInterfaceError("Invalid interface type and number.")
        self._device.add_interface(interface)


# --- Console loop ----------------------------------------------------------------


def run_console(
    state: NetworkState,
    hostname: str,
    lines: Iterable[str] | None = None,
    write: Callable[[str], None] = lambda s: None,
    scenario: Scenario | None = None,
    on_success: Callable[[], None] | None = None,
    on_connect: Callable[[str], None] | None = None,
    style_prompt: Callable[[str], str] = str,
    render_report: Callable[[Assessment, bool], str] | None = None,
    on_assess: Callable[[Assessment, bool], None] | None = None,
) -> None:
    """Run an interactive device session over ``lines``/``write``.

    ``lines`` supplies input (normally ``sys.stdin``) and is used when no
    interactive TTY is attached. ``write`` is a *verbatim* terminal writer:
    strings are appended exactly as given (newlines included — the loop adds
    them where it wants them). On a TTY the prompt is written inline and the
    line editor takes over the rest of that row; raw mode applies to input
    only, so output keeps ``OPOST``/``ONLCR`` and every prompt stays anchored
    at column 0. The editor supports cursor movement, prompt-aware wrapping
    with continuation indent, and ↑/↓ command-buffer traversal over a
    session-scoped, in-memory history. ``scenario`` enables
    ``assess``/``submit``. ``on_success`` is called after every accepted
    command (the CLI saves progress there). ``on_connect`` receives the device
    name when ``connect`` moves the session, before ``on_success``.
    ``style_prompt`` may colour the prompt on a TTY without changing its text;
    ``render_report`` replaces the plain report, given the assessment and
    whether hints were asked for. ``on_assess`` receives the same before the
    report is shown.

    Ends on ``exit`` in user EXEC (raising :class:`SessionExit`), on Ctrl-C or
    Ctrl-D on an empty line (TTY), or on end of input (pipe).
    """
    session = CliSession(
        state, hostname, scenario=scenario, render_report=render_report, on_assess=on_assess
    )

    # Detect whether we are on a TTY and can use raw terminal mode.
    input_mode: _InputMode = _InputMode.PIPE
    if sys.platform != "win32":
        try:
            if sys.stdin is not None and hasattr(sys.stdin, "fileno"):
                fileno = sys.stdin.fileno()
                if os.isatty(fileno):
                    input_mode = _InputMode.TTY
        except Exception:
            input_mode = _InputMode.PIPE
    session._input_mode = input_mode

    write(f"Connecting to {hostname}...\n")

    if input_mode is _InputMode.TTY:
        # Enter raw mode so arrow keys, backspace, and control keys behave
        # interactively. Output stays cooked (see _enable_raw_mode), which is
        # what keeps every prompt anchored at column 0.
        session._enable_raw_mode()
        session._terminal_editor = _TerminalEditor(
            sys.stdin, session._buffer, sys.stdout, session.prompt()
        )
        session._terminal_editor.style_prompt = style_prompt

    try:
        while True:
            prompt = session.prompt()
            if input_mode is _InputMode.TTY:
                # TTY: the prompt is rendered inline (with the conventional
                # single-space separator) and the editor owns the rest of
                # that row.
                tty_prompt = f"{prompt} "
                write(style_prompt(tty_prompt))
                line, eof_requested = session._read_line(tty_prompt)
                if eof_requested:
                    # Ctrl-C / Ctrl-D on an empty line ends the session,
                    # exactly like pipe EOF.
                    write("\n")
                    return
            else:
                # Pipe: prompts are transcript lines, each on its own row.
                write(f"{prompt}\n")
                line, had_input = _read_pipe_line(lines)
                if not had_input:
                    # EOF: end the session exactly like the committed contract
                    # (input exhaustion terminates, without raising).
                    return
            previous = session.device
            is_command = bool(line.strip()) and not line.lstrip().startswith("!")
            output = session.execute(line)
            if output:
                write(f"{output}\n")
            if on_connect is not None and session.device is not previous:
                on_connect(session.device.node_id)
            if on_success is not None and is_command and session.history[-1].ok:
                on_success()
    finally:
        if input_mode is _InputMode.TTY:
            session._disable_raw_mode()


def _read_pipe_line(lines: Iterable[str] | None) -> tuple[str, bool]:
    """Read one line from a pipe (or the non-TTY code path).

    ``lines`` is an iterable of pre-supplied lines (for example, when the
    student runs ``netlab console < input.txt``) or ``sys.stdin`` when no
    interactive TTY is present. Returns ``(line, had_input)``; ``had_input``
    is ``False`` only at EOF, which the session loop treats as termination.
    """
    if lines is None:
        lines = sys.stdin
    for line in lines:
        return line, True
    return "", False
