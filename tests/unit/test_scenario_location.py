"""Labs are found from any folder, installed or from a checkout."""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

import netlab.scenarios.loader as loader
from netlab.cli.app import app

ROOT = Path(__file__).parents[2]
LAB = ROOT / "scenarios" / "vlan" / "ccna-vlan-001.yaml"


def _run(*args: str, input: str = ""):
    return CliRunner().invoke(app, list(args), input=input)


@pytest.fixture()
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_every_command_works_outside_the_repository(elsewhere: Path) -> None:
    listed = _run("list")
    assert listed.exit_code == 0, listed.output
    assert "ccna-vlan-001" in listed.output
    for args in (
        ("devices", "--scenario-id", "ccna-vlan-001"),
        ("save", "ccna-vlan-001"),
        ("status", "ccna-vlan-001"),
        ("assess", "ccna-vlan-001"),
        ("resume", "ccna-vlan-001"),
        ("reset", "ccna-vlan-001"),
        ("reset", "--all"),
        ("start", "ccna-trunk-001"),
        ("console", "ccna-trunk-002"),
    ):
        result = _run(*args, input="exit\n")
        assert result.exit_code == 0, (args, result.output)


def test_local_folder_wins_over_the_bundled_labs(elsewhere: Path) -> None:
    (elsewhere / "scenarios").mkdir()
    shutil.copy(LAB, elsewhere / "scenarios")
    output = _run("list").output
    assert "ccna-vlan-001" in output
    assert "ccna-trunk-001" not in output


def test_option_wins_over_everything(elsewhere: Path) -> None:
    (elsewhere / "scenarios").mkdir()
    shutil.copy(LAB, elsewhere / "scenarios")
    (elsewhere / "empty").mkdir()
    assert "No scenarios found in empty" in _run("list", "--scenarios-dir", "empty").output


def test_installed_labs_win_over_the_checkout(
    elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = elsewhere / "installed"
    installed.mkdir()
    monkeypatch.setattr(loader, "PACKAGED_SCENARIOS_DIR", installed)
    assert loader.default_scenarios_dir() == installed


def test_build_puts_the_labs_where_the_loader_looks() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    included = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    package = Path(loader.__file__).parents[1]
    target = loader.PACKAGED_SCENARIOS_DIR.relative_to(package.parent)
    assert included == {"scenarios": target.as_posix()}
