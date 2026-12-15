"""Typer application exposing the ``netlab`` console script (doc §10.1).

Presentation flows through :mod:`netlab.cli.ui` — one printer, one message
vocabulary, dividing lines, and session welcome/farewell blocks (the CLI's
Argenta-inspired layer, https://argenta.wiki/). Command handlers here decide
*what* is reported; ``ui`` decides how it looks.
"""

import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from typing import Annotated

import typer
from rich.text import Text

from netlab import __version__
from netlab.cli import panels, ui
from netlab.diagram import render_diagram
from netlab.grading.models import Assessment
from netlab.network.state import NetworkState
from netlab.persistence import SessionSnapshot
from netlab.scenarios import (
    build_initial_state,
    default_scenarios_dir,
    discover_scenarios,
    resolve_scenario,
)
from netlab.scenarios.schema import Difficulty, Scenario


def _version_callback(value: bool) -> None:
    if value:
        ui.line(f"netlab {__version__}")
        raise typer.Exit()


app = typer.Typer(
    help="NetLab CLI — Adaptive Cisco Networking Laboratory and Assessment Environment.",
    no_args_is_help=True,
)


# Commands always receive a Path: the callback fills in the default when they
# run, because it depends on the current directory.
ScenariosDir = Annotated[
    Path,
    typer.Option(
        help="Directory containing scenario YAML files. Defaults to ./scenarios "
        "if it exists, otherwise the labs that come with NetLab.",
        callback=lambda value: value if value is not None else default_scenarios_dir(),
    ),
]


def _guard[**P](func: Callable[P, None]) -> Callable[P, None]:
    """Route every domain failure through the one system error handler.

    The Argenta model (https://argenta.wiki/root/error_handling.html): no
    exception goes unhandled because a default handler exists for each case.
    Here that handler is :func:`netlab.cli.ui.fail` — before it, every
    command grew its own ``except NetLabError → red message → exit 1``
    boilerplate, and the commands that missed one (``devices`` with an
    unknown scenario id, for example) dumped a raw Python traceback at the
    student.
    """

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        from netlab.core.errors import NetLabError

        try:
            func(*args, **kwargs)
        except NetLabError as exc:
            ui.fail(str(exc))

    return wrapper


@app.callback()
def _root(
    version: Annotated[
        bool | None,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Print the NetLab CLI version and exit.",
        ),
    ] = None,
) -> None:
    """NetLab CLI — Adaptive Cisco Networking Laboratory and Assessment Environment."""


@app.command()
def version() -> None:
    """Print the NetLab CLI version."""
    ui.line(f"netlab {__version__}")


def _resolve_scenario_id(
    argument: str | None, option: str | None, *, command: str, required: bool = True
) -> str | None:
    """Accept the scenario id as a positional argument *or* a long option.

    ``netlab start ccna-vlan-001`` and ``netlab start --scenario-id
    ccna-vlan-001`` are both accepted; giving both forms is an error so the
    intent is never ambiguous. Commands that can act on *all* sessions
    (``status``) pass ``required=False`` and get ``None`` for "no id given".
    """
    if argument is not None and option is not None:
        raise typer.BadParameter(
            f"give the scenario id either positionally or via the option, not both "
            f"(got {argument!r} and {option!r})",
        )
    scenario_id = argument if argument is not None else option
    if scenario_id is None:
        if not required:
            return None
        name = "--scenario" if command == "console" else "--scenario-id"
        raise typer.BadParameter(
            f"missing scenario id: "
            f"netlab {command} <scenario-id> or netlab {command} {name} <scenario-id>"
        )
    return scenario_id


def _difficulty_filter(value: str | None) -> str | None:
    """Validate the ``--difficulty`` filter value (kept lowercase for YAML ids)."""
    if value is None:
        return None
    lowered = value.lower()
    levels = [level.value for level in Difficulty]
    if lowered not in levels:
        raise typer.BadParameter(
            f"invalid difficulty {value!r} (expected: {', '.join(levels)})"
        )
    return lowered


def _device_summary(scenario: object) -> str:
    """Compact one-line summary of the scenario's topology for ``list`` output."""
    devices = getattr(scenario, "topology", None)
    if devices is None:
        return ""
    devs = getattr(devices, "devices", [])
    parts: list[str] = []
    for spec in devs:
        kind = getattr(spec, "type", "")
        ifaces = getattr(spec, "interfaces", [])
        n = len(ifaces)
        suffix = f" + {n} interfaces" if n else ""
        parts.append(
            f"{getattr(spec, 'name', '?')} ({kind}{suffix})"
        )
    return ", ".join(parts)


def _render_scenario_entry(scenario: object, *, diagram: bool) -> None:
    """One ``netlab list`` entry: id/tag/title, aligned metadata, diagram, hint.

    Labels are column-aligned (``devices:`` / ``estimated:``) and the
    difficulty tag carries its colour, so a student scans the list instead of
    reading it. The diagram keeps its 6-space indent — it is content nested
    under the entry, not a sibling of it.
    """
    difficulty = getattr(scenario.difficulty, "value", "")
    head = Text()
    head.append(scenario.id, style="bold cyan")
    head.append("  ")
    head.append(
        f"[{difficulty}]",
        style=ui.difficulty_style(difficulty),
    )
    head.append("  ")
    head.append(scenario.title, style="bold")
    ui.line(head)

    meta = getattr(scenario, "metadata", None)
    minutes = getattr(meta, "estimated_minutes", None)
    ui.line(f"      {'devices:':<11} {_device_summary(scenario)}")
    if minutes:
        ui.line(f"      {'estimated:':<11} {minutes} min")
    if diagram:
        ui.line()
        for row in render_diagram(scenario.topology).splitlines():
            ui.line(f"      {row}" if row else "")
        ui.line()
    ui.line(f"      start: netlab start {scenario.id}", style="dim")
    ui.line()


def _saved_score(scenario: object) -> int | str | None:
    """Percentage the saved session earns now; ``None`` without a session."""
    from netlab.core.errors import NetLabError
    from netlab.grading import grade
    from netlab.persistence import has_session, load_session

    if not has_session(scenario.id):
        return None
    try:
        _snapshot, state = load_session(scenario.id)
        return grade(scenario, state).percentage
    except NetLabError:
        return "unreadable"  # netlab status says why


@app.command("list")
@_guard
def list_scenarios(
    difficulty: Annotated[
        str | None,
        typer.Option(
            case_sensitive=False,
            help="Only show scenarios with this difficulty "
            "(beginner, intermediate, advanced, exam or troubleshooting).",
        ),
    ] = None,
    diagram: Annotated[
        bool | None,
        typer.Option(
            "--diagram/--no-diagram",
            help="Render an ASCII topology diagram of each scenario. Off by default "
            "in a terminal, on by default when the output is piped.",
            show_default=False,
        ),
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """List available scenarios (invalid files are reported and skipped)."""
    difficulty_filter = _difficulty_filter(difficulty)
    loaded, errors = discover_scenarios(scenarios_dir)
    if difficulty_filter is not None:
        loaded = [
            entry
            for entry in loaded
            if entry[1].difficulty.value == difficulty_filter
        ]
    if not loaded and not errors:
        ui.info(f"No scenarios found in {scenarios_dir}")
        return
    if loaded and panels.enabled():
        panels.lab_table(
            [(scenario, _saved_score(scenario)) for _path, scenario in loaded],
            diagrams=bool(diagram),
        )
    elif loaded:
        ui.header("NetLab scenarios")
        for index, (_path, scenario) in enumerate(loaded):
            if index:
                ui.rule()
            _render_scenario_entry(scenario, diagram=diagram is not False)
    for _path, message in errors:
        ui.error(f"{_path}: {message}")
    if errors:
        raise typer.Exit(code=1)


def _console_write(text: str) -> None:
    """Verbatim terminal writer for interactive console sessions.

    ``run_console``'s contract is a writer that appends exactly the text it is
    given (newlines included): the prompt is intentionally written inline so
    the line editor can anchor its redraws to it. ``typer.echo`` must not be
    used here — it appends its own newline, which pushes the prompt onto its
    own line and double-spaces command output.
    """
    sys.stdout.write(text)
    sys.stdout.flush()


def _pick_device(scenario: object, device: str | None, *, quiet: bool = False) -> str:
    """Resolve the device hostname to connect to.

    When ``device`` is given it is used as-is. When omitted, pick a sensible
    default: a single switch or router if the scenario has exactly one, otherwise
    raise an error pointing at ``netlab devices`` / the scenario's device list.
    ``quiet`` leaves out the message about the choice.
    """
    devs = scenario.topology.devices
    names = [spec.name for spec in devs]
    if device is not None:
        if device not in names:
            raise typer.BadParameter(
                f"device {device!r} not in scenario. Devices: {', '.join(names)}"
            )
        return device
    if len(devs) == 1:
        return names[0]
    # Prefer a switch, then a router, then the first device — but only as a
    # guess when the student forgot to specify one; be explicit about it.
    for pref in ("switch", "router"):
        for spec in devs:
            if getattr(spec, "type", "") == pref:
                if not quiet:
                    ui.warning(
                        f"Multiple devices in this scenario; connecting to {spec.name} "
                        f"(the {pref}) by default."
                    )
                return spec.name
    if not quiet:
        ui.warning(
            f"Multiple devices in this scenario; connecting to {names[0]} by default."
        )
    return names[0]


def _session_banner(
    scenario: object, hostname: str, *, resumed: bool = False
) -> None:
    """Welcome block for a device session (Argenta's ``initial_message``).

    Framed by dynamic dividing lines so the transition from shell command to
    interactive session is unmistakable; objectives ride inside the frame.
    The dim tip names the session's exit ramps — the same startup-hint role
    Argenta's ``PredefinedMessages`` play.
    """
    if panels.enabled():
        panels.welcome(scenario, hostname, resumed=resumed)
        return
    if resumed:
        title = (
            f"Resuming scenario {scenario.id} — {scenario.title} (saved session)."
        )
    else:
        title = f"Starting scenario {scenario.id} — {scenario.title}"
    lines = [title, f"Device: {hostname}  |  Difficulty: {scenario.difficulty.value}"]
    objectives = getattr(scenario, "objectives", None) or []
    if objectives:
        lines.append("")
        lines.append("Objectives:")
        lines.extend(f"  • {objective}" for objective in objectives)
    ui.banner(*lines)
    ui.hint("Tip", "type 'help' or '?' for commands")
    names = [spec.name for spec in scenario.topology.devices]
    if len(names) > 1:
        ui.hint("Switch device", f"'connect <device>' ({', '.join(names)})")
    ui.hint(
        "Quit",
        f"'exit' at the {hostname}> prompt, or Ctrl-C / Ctrl-D on an empty line",
    )
    ui.hint(
        "Save",
        "automatic after every command — quitting never loses work",
    )


def _refuse_to_overwrite(scenario_id: str, hostname: str, *, fresh: bool) -> None:
    """Stop before a new session would replace saved progress.

    Sessions save themselves, so starting a lab that already has a save would
    overwrite it. ``--fresh`` is the explicit way to ask for that.
    """
    from netlab.persistence import has_session

    if fresh or not has_session(scenario_id):
        return
    ui.error(f"{scenario_id} already has saved progress.")
    ui.hint("Continue with", f"netlab resume {scenario_id} --device {hostname}")
    ui.hint("Start over with", f"netlab start {scenario_id} --fresh")
    raise typer.Exit(code=1)


def _changed_notice(scenario: object, started_version: int | None) -> str | None:
    """What to say when a lab was edited after this session began.

    The saved work is graded by the lab as it is now, so the score can move
    without the student touching anything.
    """
    if started_version is None or started_version == scenario.version:
        return None
    return (
        f"{scenario.id} has changed since you started it (version "
        f"{started_version}, now {scenario.version}), so your score may differ. "
        f"To start over on the new version: netlab reset {scenario.id}"
    )


def _warn_if_changed(scenario: object, started_version: int | None) -> None:
    notice = _changed_notice(scenario, started_version)
    if notice is not None:
        ui.warning(notice)


def _autosaver(
    scenario_id: str,
    attached: Callable[[], str],
    state: object,
    version: int | None = None,
) -> Callable[[], None]:
    """A callback that saves ``state`` after each accepted command.

    ``attached`` names the device the session is on now, so a resume returns
    there even after ``connect``.

    This is what survives a closed terminal or a killed process. A failure
    warns once instead of ending the lab: the final save in
    :func:`_end_session` still reports it as an error.
    """
    from netlab import persistence

    warned = False

    def save() -> None:
        nonlocal warned
        try:
            persistence.save_session(scenario_id, attached(), state, version)
        except persistence.PersistenceError as exc:
            if not warned:
                ui.warning(f"Autosave failed, progress is not on disk: {exc}")
            warned = True

    return save


def _recorder(scenario: Scenario) -> Callable[[Assessment, bool], None]:
    """A callback that adds each submit to the history.

    The report matters more than the history, so a failure only warns.
    """
    from netlab.telemetry import HistoryError, record_submit

    def record(assessment: Assessment, hints: bool) -> None:
        try:
            record_submit(scenario, assessment, hints=hints)
        except HistoryError as exc:
            ui.warning(f"This submit is not in your history: {exc}")

    return record


def _end_session(
    scenario_id: str, hostname: str, state: object, version: int | None
) -> None:
    """Persist the session's *final* state, then render the farewell.

    Every termination path funnels here — ``exit``, Ctrl-C/Ctrl-D, pipe EOF —
    so leaving a session can never discard work. ``state`` is the live
    :class:`NetworkState` the session mutated in place (``run_console`` never
    rebinds it). A failed save surfaces through ``_guard`` as an error and
    *suppresses* the farewell: we never claim "progress saved" unless it is.
    """
    from netlab.persistence import save_session

    save_session(scenario_id, hostname, state, version)
    ui.farewell(scenario_id)


def _run_session(
    scenario: object, hostname: str, state: object, version: int | None
) -> None:
    """Run one console session, saving throughout and when it ends.

    ``version`` is the lab version the work was started on, which a resumed
    session keeps.
    """
    from netlab.ios import SessionExit, run_console

    def connected(device: str) -> None:
        nonlocal hostname
        hostname = device

    framed = panels.enabled()
    try:
        run_console(
            state,
            hostname,
            sys.stdin,
            _console_write,
            scenario=scenario,
            on_success=_autosaver(scenario.id, lambda: hostname, state, version),
            on_connect=connected,
            style_prompt=panels.style_prompt if framed else str,
            render_report=panels.score_report if framed else None,
            on_assess=_recorder(scenario),
        )
    except SessionExit:
        pass
    _end_session(scenario.id, hostname, state, version)


@app.command("devices")
@_guard
def list_devices(
    scenario_id: Annotated[
        str, typer.Option(help="Scenario id to inspect (run ``netlab list`` to see ids).")
    ],
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """List the devices in a scenario (hostnames, types, interfaces).

    Example::

        netlab devices --scenario-id ccna-vlan-001
    """
    _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
    ui.line(f"Scenario: {scenario.id} — {scenario.title}", style="bold")
    difficulty = scenario.difficulty.value
    ui.line(f"Difficulty: {difficulty}", style=ui.difficulty_style(difficulty))
    ui.rule()
    ui.line("Devices", style="bold")
    for spec in scenario.topology.devices:
        kind = getattr(spec, "type", "")
        ui.line(f"  {spec.name}  ({kind})")
        for iface in getattr(spec, "interfaces", []):
            name = getattr(iface, "name", "")
            description = getattr(iface, "description", "") or "(no description)"
            ui.line(f"      {name}: {description}")
        ui.line()
    ui.line("Topology:", style="bold")
    for row in render_diagram(scenario.topology).splitlines():
        ui.line(f"  {row}" if row else "")
    ui.line()


@app.command("start")
@_guard
def start_scenario(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id to start, e.g. ccna-vlan-001 (run ``netlab list`` "
            "to see ids). Alternatively use --scenario-id.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id to start (alternative to "
                     "the positional argument)."),
    ] = None,
    device: Annotated[
        str | None,
        typer.Option(
            help="Device hostname to connect to (e.g. SW1). Omitted when the "
            "scenario has one device — use ``netlab devices`` to see choices."
        ),
    ] = None,
    fresh: Annotated[
        bool,
        typer.Option(
            "--fresh",
            help="Start over, replacing any saved progress for this scenario.",
        ),
    ] = False,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Load a scenario and start an interactive IOS-like session.

    This is the friendliest way to begin a lab. If you omit ``--device`` and the
    scenario contains a single device, it is selected automatically. Otherwise you
    are told which device was chosen and can restart with an explicit ``--device``
    if you prefer a different one.

    Examples::

        netlab start ccna-vlan-001              # connects to the default device
        netlab start ccna-vlan-001 --device SW1 # connects to SW1 specifically
        netlab start ccna-vlan-001 --fresh      # discards saved progress
        netlab devices ccna-vlan-001            # list devices before choosing
    """
    from netlab.persistence import session_lock

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="start"
    )
    _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
    hostname = _pick_device(scenario, device)
    with session_lock(scenario.id):
        _refuse_to_overwrite(scenario.id, hostname, fresh=fresh)
        _session_banner(scenario, hostname)
        state = build_initial_state(scenario)
        _run_session(scenario, hostname, state, scenario.version)


@app.command()
@_guard
def console(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id to load, e.g. ccna-vlan-001. Alternatively use --scenario.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario", help="Scenario id to load (alternative to the "
                     "positional argument)."),
    ] = None,
    device: Annotated[
        str | None,
        typer.Option(
            help="Device hostname to connect to (e.g. SW1). If omitted, the "
            "default device is chosen automatically — use ``netlab devices`` "
            "to see choices."
        ),
    ] = None,
    fresh: Annotated[
        bool,
        typer.Option(
            "--fresh",
            help="Start over, replacing any saved progress for this scenario.",
        ),
    ] = False,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Start an interactive IOS-like session on one device of a scenario.

    ``netlab console`` is the low-level entry point. Most students should use
    ``netlab start <id>`` instead, which prints objectives and selects a device
    automatically when possible.

    Examples::

        netlab console --scenario ccna-vlan-001 --device SW1
        netlab console --scenario ccna-vlan-001          # device chosen automatically
    """
    from netlab.persistence import session_lock

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="console"
    )
    _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
    hostname = _pick_device(scenario, device)
    with session_lock(scenario.id):
        _refuse_to_overwrite(scenario.id, hostname, fresh=fresh)
        _session_banner(scenario, hostname)
        state = build_initial_state(scenario)
        _run_session(scenario, hostname, state, scenario.version)


@app.command()
@_guard
def save(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id whose current session should be saved. "
            "Alternatively use --scenario-id.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    device: Annotated[
        str | None,
        typer.Option(
            help="Device hostname to reconnect to on resume (e.g. SW1). "
            "Omitted when the scenario has one device."
        ),
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Create the session file for a scenario (JSON, decision B12).

    Interactive sessions persist their final state automatically when they
    end, so this command only *creates* a session — from the scenario's
    initial state — e.g. to ``netlab assess`` a lab before starting it. An
    existing session is never overwritten: that file holds live progress,
    and clobbering it with initial state would destroy work. Use
    ``netlab reset`` to start over deliberately.

    Examples::

        netlab save ccna-vlan-001
        netlab save ccna-vlan-001 --device SW1
    """
    from netlab.persistence import has_session, save_session, sessions_dir

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="save"
    )
    _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
    if has_session(scenario_id):
        ui.info(
            f"Session for {scenario_id} already exists — progress is saved "
            "automatically whenever a session ends."
        )
        ui.hint("Start over with", f"netlab reset {scenario_id}")
        return
    state = build_initial_state(scenario)
    hostname = device if device is not None else _pick_device(scenario, None)
    path = save_session(scenario_id, hostname, state, scenario.version)
    ui.success(f"Session for {scenario_id} saved to {path}")
    ui.hint("Resume with", f"netlab resume {scenario_id}")
    ui.hint("Sessions directory", str(sessions_dir()))


@app.command()
@_guard
def resume(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id to resume. Alternatively use --scenario-id.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    device: Annotated[
        str | None,
        typer.Option(
            help="Device hostname to reconnect to (e.g. SW1); overrides the "
            "hostname recorded at save time."
        ),
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Resume a saved session (restores the saved network state).

    The restored state is authoritative: every configuration you saved is
    back, and ``assess``/``submit`` inside the session grades it against the
    scenario's requirements.

    Examples::

        netlab resume ccna-vlan-001
        netlab resume ccna-vlan-001 --device R1
    """
    from netlab.persistence import session_lock

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="resume"
    )
    with session_lock(scenario_id):
        scenario, hostname, state, version = _restore(scenarios_dir, scenario_id, device)
        _session_banner(scenario, hostname, resumed=True)
        _warn_if_changed(scenario, version)
        _run_session(scenario, hostname, state, version)


def _restore(
    scenarios_dir: Path, scenario_id: str, device: str | None
) -> tuple[Scenario, str, NetworkState, int | None]:
    """A saved session: ``(scenario, hostname, state, lab version it began on)``."""
    from netlab.persistence import PersistenceError, load_session

    snapshot, state = load_session(scenario_id)
    _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
    hostname = device if device is not None else snapshot.hostname
    names = [spec.name for spec in scenario.topology.devices]
    if hostname not in names:
        raise PersistenceError(
            f"saved device {hostname!r} is not part of scenario "
            f"{scenario_id!r} (devices: {', '.join(names)})"
        )
    return scenario, hostname, state, snapshot.scenario_version


def _is_interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


@app.command()
@_guard
def tui(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(metavar="[SCENARIO-ID]", help="Scenario id to open."),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    device: Annotated[
        str | None, typer.Option(help="Device hostname to connect to (e.g. SW1).")
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Choose a lab, or open the one named: network, objectives and console together.

    Continues saved progress if there is any. ``start`` and ``resume`` open the
    same session in the ordinary console.

    Example::

        netlab tui
        netlab tui ccna-vlan-001
    """
    interactive = _is_interactive()
    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="tui", required=not interactive
    )
    if not interactive:
        ui.fail(f"the full screen needs a terminal; use: netlab start {scenario_id}")
    if scenario_id is not None:
        _open_full_screen(scenarios_dir, scenario_id, device)
        ui.farewell(scenario_id)
        return
    if device is not None:
        raise typer.BadParameter("--device needs a lab: netlab tui <lab> --device <name>")
    _start_screen(scenarios_dir)


def _start_screen(scenarios_dir: Path) -> None:
    """Choose a lab, work on it, and come back, until the student quits."""
    from netlab.cli.startscreen import StartApp  # slow to load, so only when needed
    from netlab.core.errors import NetLabError
    from netlab.persistence import list_sessions

    loaded, errors = discover_scenarios(scenarios_dir)
    if not loaded:
        ui.fail(f"no labs found in {scenarios_dir}; see: netlab list")
    notice = None
    if errors:
        notice = Text(
            f"{len(errors)} lab file(s) could not be read; see: netlab list", style="yellow"
        )
    snapshots, _problems = list_sessions()
    selected = next((snapshot.scenario_id for snapshot in snapshots), None)
    intro = True
    while True:
        screen = StartApp(
            [(scenario, _saved_score(scenario)) for _path, scenario in loaded],
            selected=selected,
            notice=notice,
            intro=intro,
        )
        intro = False
        selected = screen.run()
        if screen.return_code:
            raise typer.Exit(code=screen.return_code)
        if selected is None:
            return
        try:
            _open_full_screen(scenarios_dir, selected, None, quiet=True)
            notice = Text(f"Progress in {selected} is saved.", style="green")
        except NetLabError as exc:  # open elsewhere, or unreadable: choose another
            notice = Text(str(exc), style="bold red")


def _open_full_screen(
    scenarios_dir: Path, scenario_id: str, device: str | None, *, quiet: bool = False
) -> None:
    """Run one lab full screen and save it. Continues saved progress."""
    from netlab.cli.fullscreen import LabApp  # slow to load, so only when needed
    from netlab.persistence import has_session, save_session, session_lock
    from netlab.telemetry import record_submit

    with session_lock(scenario_id):
        if has_session(scenario_id):
            scenario, hostname, state, version = _restore(scenarios_dir, scenario_id, device)
        else:
            _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
            hostname = _pick_device(scenario, device, quiet=quiet)
            state, version = build_initial_state(scenario), scenario.version

        def save(attached: str) -> None:
            save_session(scenario_id, attached, state, version)

        screen = LabApp(
            scenario,
            state,
            hostname,
            save=save,
            record=lambda assessment, hints: record_submit(scenario, assessment, hints=hints),
            notice=_changed_notice(scenario, version),
        )
        screen.run()
        save(screen.session.device.node_id)
        if screen.return_code:
            raise typer.Exit(code=screen.return_code)


@app.command()
@_guard
def reset(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id whose saved session should be reset. "
            "Alternatively use --scenario-id, or pass --all.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    hard: Annotated[
        bool,
        typer.Option(
            "--hard",
            help="Delete the saved session entirely (default is a soft reset "
            "back to the scenario's initial state).",
        ),
    ] = False,
    reset_all: Annotated[
        bool,
        typer.Option("--all", help="Reset every saved session."),
    ] = False,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Reset saved sessions: soft (back to initial state) or hard (deleted).

    Examples::

        netlab reset ccna-vlan-001           # soft reset
        netlab reset ccna-vlan-001 --hard    # delete the saved session
        netlab reset --all --hard            # delete every saved session
    """
    from netlab.persistence import reset_all_sessions, reset_session

    if reset_all:
        skipped: list[tuple[str, str]] = []
        count = reset_all_sessions(
            hard=hard,
            scenario_dir=scenarios_dir,
            on_skip=lambda skipped_id, reason: skipped.append((skipped_id, reason)),
        )
        ui.success(
            f"Reset {count} saved session(s) ({'hard' if hard else 'soft'})."
        )
        for skipped_id, reason in skipped:
            ui.error(f"{skipped_id} left unchanged: {reason}")
        if skipped:
            raise typer.Exit(code=1)
        return
    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="reset"
    )
    message = reset_session(scenario_id, scenarios_dir, hard=hard)
    ui.success(message)


def _format_saved_at(saved_at: datetime) -> str:
    """Render a snapshot timestamp uniformly as ``2026-10-14 12:34 UTC``."""
    if saved_at.tzinfo is not None:
        saved_at = saved_at.astimezone(UTC)
    return f"{saved_at:%Y-%m-%d %H:%M} UTC"


def _render_status_index(
    scenarios_dir: Path,
    snapshots: list[SessionSnapshot],
    problems: list[tuple[Path, str]],
) -> None:
    """List every saved session: id, device, save time, scenario title.

    Columns are padded to the widest value so the index scans as a table.
    Unreadable session files are reported per file (red, exit 1 — mirroring
    ``netlab list``'s handling of broken scenario YAML) instead of hiding the
    sessions that do work.
    """
    from netlab.core.errors import NetLabError
    from netlab.persistence import sessions_dir

    if not snapshots and not problems:
        ui.info("No saved sessions.")
        ui.hint(
            "Start a lab with",
            "netlab start <scenario-id> (netlab list shows the ids)",
        )
        return
    if snapshots:
        ui.header("Saved sessions")
        id_width = max(len(snap.scenario_id) for snap in snapshots)
        host_width = max(len(snap.hostname) for snap in snapshots)
        for snapshot in snapshots:
            try:
                _path, scenario = resolve_scenario(
                    scenarios_dir, snapshot.scenario_id
                )
                suffix, suffix_style = scenario.title, None
            except NetLabError:
                suffix, suffix_style = "(scenario YAML not found)", "yellow"
            row = Text()
            row.append(snapshot.scenario_id, style="bold cyan")
            row.append(" " * (id_width - len(snapshot.scenario_id) + 2))
            row.append(snapshot.hostname)
            row.append(" " * (host_width - len(snapshot.hostname) + 2))
            row.append(_format_saved_at(snapshot.saved_at))
            row.append("  ")
            row.append(suffix, style=suffix_style)
            ui.line(row)
    for path, message in problems:
        ui.error(f"{path.name}: {message.splitlines()[0]}")
    ui.line()
    ui.hint("Sessions directory", str(sessions_dir()))


@app.command()
@_guard
def status(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id to inspect. Omit to list every saved session.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Show saved sessions: what is on disk, its score, and what to do next.

    With no id, every saved session is listed — device, save time, scenario
    title, plus any unreadable session files. With an id, one session is
    detailed: device, when it was saved, and the score its saved state would
    earn right now (grade() over the persisted state — the same engine
    ``assess`` uses).

    Examples::

        netlab status
        netlab status ccna-vlan-001
    """
    from netlab.core.errors import NetLabError
    from netlab.grading import grade
    from netlab.persistence import list_sessions, load_session, sessions_dir

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="status", required=False
    )
    if scenario_id is None:
        snapshots, problems = list_sessions()
        _render_status_index(scenarios_dir, snapshots, problems)
        if problems:
            raise typer.Exit(code=1)
        return

    # Detail mode: the session file itself is the source of truth — load_session
    # reports missing/unreadable saves through _guard.
    snapshot, state = load_session(scenario_id)
    title: str | None = None
    scenario = None
    try:
        _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
        title = scenario.title
    except NetLabError as exc:
        ui.warning(str(exc))

    heading = f"Saved session: {scenario_id}"
    if title is not None:
        heading += f" — {title}"
    ui.banner(heading)
    ui.hint("Device", snapshot.hostname)
    ui.hint("Saved at", _format_saved_at(snapshot.saved_at))
    if scenario is not None:
        _warn_if_changed(scenario, snapshot.scenario_version)
        try:
            assessment = grade(scenario, state)
        except NetLabError as exc:
            # The session exists — a scoring failure must not hide it.
            ui.warning(f"Could not score the saved state: {exc}")
        else:
            ui.hint(
                "Score",
                f"{assessment.earned_points} / {assessment.total_points} "
                f"({assessment.percentage}%)",
            )
    ui.line()
    ui.hint("Resume with", f"netlab resume {scenario_id}")
    ui.hint("Assess with", f"netlab assess {scenario_id}")
    ui.hint("Start over with", f"netlab reset {scenario_id}")
    ui.hint("Sessions directory", str(sessions_dir()))


@app.command()
@_guard
def assess(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id whose saved session should be graded. "
            "Alternatively use --scenario-id.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
    hints: Annotated[
        bool,
        typer.Option("--hints", help="Also show how to fix each lost point."),
    ] = False,
) -> None:
    """Grade a saved session outside the device shell.

    Runs the deterministic grading engine against the saved network state and
    prints the assessment report — the same report ``submit`` renders inside
    a session.

    Example::

        netlab assess ccna-vlan-001
        netlab assess ccna-vlan-001 --hints
    """
    from netlab.grading import grade, render_assessment
    from netlab.persistence import load_session

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="assess"
    )
    _snapshot, state = load_session(scenario_id)
    _path, scenario = resolve_scenario(scenarios_dir, scenario_id)
    _warn_if_changed(scenario, _snapshot.scenario_version)
    assessment = grade(scenario, state)
    _recorder(scenario)(assessment, hints)
    if panels.enabled():
        typer.echo(panels.score_report(assessment, hints))
    else:
        ui.line(render_assessment(assessment, hints=hints))


def _percent(percentage: int) -> Text:
    return Text(f"{percentage}%", style=panels.score_style(percentage))


def _table(title: str, headings: Sequence[str], rows: Sequence[Sequence[Text]]) -> None:
    """Framed in a terminal with room for it, aligned plain text otherwise."""
    if panels.enabled():
        panels.data_table(title, headings, rows)
        return
    ui.header(title)
    widths = [max(len(cell) for cell in column) for column in zip(headings, *rows, strict=True)]
    for row in [[Text(heading, style="dim") for heading in headings], *rows]:
        line = Text()
        for cell, width in zip(row, widths, strict=True):
            line.append_text(cell).append(" " * (width - len(cell) + 2))
        line.rstrip()
        ui.line(line)
    ui.line()


@app.command()
@_guard
def progress(
    scenario_argument: Annotated[
        str | None,
        typer.Argument(
            metavar="[SCENARIO-ID]",
            help="Scenario id whose submits to list. Omit for all labs and topics.",
        ),
    ] = None,
    scenario_id_option: Annotated[
        str | None,
        typer.Option("--scenario-id", help="Scenario id (alternative to the "
                     "positional argument)."),
    ] = None,
    scenarios_dir: ScenariosDir = None,  # type: ignore[assignment]
) -> None:
    """Show how your scores develop and which topics to review.

    Every ``submit`` and ``assess`` is remembered on this computer, also after
    ``netlab reset``. With an id, every submit of that lab is listed.

    Examples::

        netlab progress
        netlab progress ccna-vlan-001
    """
    from netlab.telemetry import load_submits, topic_progress

    scenario_id = _resolve_scenario_id(
        scenario_argument, scenario_id_option, command="progress", required=False
    )
    submits = load_submits(scenario_id)
    if not submits:
        if scenario_id is not None:
            resolve_scenario(scenarios_dir, scenario_id)  # a typo is not "no submits"
        ui.info(f"No submits yet{f' for {scenario_id}' if scenario_id else ''}.")
        ui.hint("Start a lab with", f"netlab start {scenario_id or '<scenario-id>'}")
        return
    if scenario_id is not None:
        _table(
            f"Submits for {scenario_id}",
            ("#", "When", "Score", "Hints", "Lost points on"),
            [
                (
                    Text(str(number)),
                    Text(_format_saved_at(submit.submitted_at)),
                    _percent(submit.percentage),
                    Text("yes" if submit.hints else "no"),
                    Text(", ".join(submit.missed_topics) or "nothing"),
                )
                for number, submit in enumerate(submits, 1)
            ],
        )
        return
    labs: dict[str, list[int]] = {}
    for submit in submits:
        labs.setdefault(submit.scenario_id, []).append(submit.percentage)
    _table(
        "Labs",
        ("Lab", "First", "Best", "Last", "Submits"),
        [
            (
                Text(lab, style="bold cyan"),
                _percent(scores[0]),
                _percent(max(scores)),
                _percent(scores[-1]),
                Text(str(len(scores))),
            )
            for lab, scores in sorted(labs.items())
        ],
    )
    _table(
        "Topics, weakest first",
        ("Topic", "Now", "Lost points in"),
        [
            (
                Text(topic.topic),
                _percent(topic.percentage),
                Text(f"{topic.missed} of {topic.submits} submits"),
            )
            for topic in topic_progress(submits)
        ],
    )
    ui.hint("Every submit of a lab", "netlab progress <scenario-id>")


def main() -> None:
    """Console-script entry point."""
    app()


if __name__ == "__main__":
    main()
