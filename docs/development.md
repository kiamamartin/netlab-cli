# Development guide

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) (project and dependency management — do not use `pip install`)

## Setup

```bash
uv sync            # create .venv, install project + dev dependencies, write uv.lock
uv run netlab version
```

## Testing

```bash
uv run pytest              # all tests
uv run pytest tests/unit   # everything except playing the labs
```

```text
tests/
├── unit/          # one part at a time: devices, parser, commands, checks, screens
├── integration/   # from typed command to assessment
└── scenarios/     # each lab played through the command line
```

Every feature comes with tests, and every bug fix with one that fails without it. Tests never touch
your own sessions: `tests/conftest.py` gives each one an empty folder. A lab is ready when it passes
[these checks](grading.md#what-every-lab-has-to-prove).

## Linting

```bash
uv run ruff check .
```

There is no type checker yet, but new code has type hints.

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request. It lints and tests on Python 3.12
and 3.14, then installs the built wheel and checks that the bundled labs are listed.

## Conventions

- **Domain-first.** The CLI and application services depend on the domain; the domain depends on
  nothing UI-related. No arbitrary dictionaries crossing module boundaries — explicit Pydantic models.
- **Single source of state.** All state lives in `NetworkState`. `show` output is rendered from it;
  graders read it. Never hard-code command output.
- **Type hints everywhere**, small functions, descriptive exceptions (`netlab.core.errors`),
  no global mutable state, no circular imports.
- **Deterministic first.** No LLM involvement in simulation or grading. AI consumes structured
  evidence only.
- **No placeholder modules.** Packages are created when they gain responsibility.

## Git discipline

Logical commits with conventional scopes, e.g.:

```text
feat(routing): add static routes and a two-router lab
fix(ios): accept interface names with a space
docs: describe the DHCP commands
chore(release): prepare 0.2.0
```

Never commit: `.env`, credentials, API keys, CML passwords, SSH keys, local databases, venvs
(enforced by `.gitignore`).

## Adding a command

1. Add a `CommandSpec` for each mode it works in: `netlab/ios/commands.py`, or the module of its
   topic in `netlab/ios/` (`acl.py`, `ospf.py`, `monitoring.py` and so on). A new topic gets its
   own module with its specs, handlers as a mixin, `show` output and configuration lines.
   `pattern` sets the shortest accepted abbreviation.
2. Write the handler and add it to `_build_handlers` in `netlab/ios/machine.py`. It changes the
   device through its model and returns the text to show, usually none.
3. If it is configuration, print it in `show running-config` so that pasting the output back gives
   the same device.
4. Add it to the [command reference](command-reference.md).

## Adding a requirement type

1. Define its model in `netlab/scenarios/schema.py` and add it to the `Requirement` union.
2. Say which kind of device it needs in `_REQUIRED_DEVICE` in `netlab/scenarios/loader.py`, and
   check any other names it refers to there.
3. Write the check, returning a `CheckOutcome`, and register it in `netlab/grading/registry.py`.
   Give it a topic name in `netlab/telemetry/__init__.py`.
4. Add the type to the pinned set in `tests/unit/test_grading.py`, and document it in
   [Scenario authoring](scenario-authoring.md) and, if it can earn half, [Grading](grading.md).

## Adding a lab

1. Put the YAML file under `scenarios/<topic>/`, and check it loads and grades as intended:
   untouched it should score nothing, and the intended solution 100.
2. Add its id to `LEARNING_ORDER` in `netlab/cli/startscreen.py` and to the pinned set in
   `tests/unit/test_scenario_loader.py`. With six devices or fewer its map fits in 80 columns:
   raise the count of drawn maps in `tests/unit/test_cli_panels.py`.
3. Play it in `tests/scenarios/`: untouched, complete, and the mistakes students make.
4. List it in the labs table of the README.

## Releasing

1. Set the version in `pyproject.toml` and `src/netlab/__init__.py`, and run `uv lock`.
2. Move the `[Unreleased]` entries in `CHANGELOG.md` under the new version and update the links at
   the bottom.
3. Run `uv build` and look in the archives: the source archive takes only what
   `[tool.hatch.build.targets.sdist]` lists, and the wheel bundles the labs.
4. When the checks on `main` are green, tag it `vX.Y.Z` and create the GitHub release.

## Workflow per feature

1. Understand the requirement and the architecture.
2. Plan the smallest coherent change.
3. Implement + write tests.
4. Run `uv run pytest && uv run ruff check .`.
5. Review the implementation.
6. Update the relevant `docs/` page.
