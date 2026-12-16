"""Network maps: where devices go and how cables run."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.cli import panels
from netlab.diagram.network_map import MapDevice, MapLink, draw_map
from netlab.scenarios import build_initial_state, load_scenario_file

LABS = sorted((Path(__file__).parents[2] / "scenarios").rglob("*.yaml"))


def _draw(
    devices: list[tuple[str, str]], links: list[MapLink], **options: object
) -> list[str]:
    lines = draw_map([MapDevice(*d) for d in devices], links, **options).lines  # type: ignore[arg-type]
    return ["".join(character for character, _role in line).rstrip() for line in lines]


def test_two_offices() -> None:
    drawing = _draw(
        [("R1", "router"), ("R2", "router"), ("PC-A", "pc"), ("SW1", "switch")],
        [
            MapLink("R1", "Gi0/0/0", "R2", "Gi0/0/1", True),
            MapLink("R1", "Gi0/0/2", "PC-A", "Eth0", True),
            MapLink("SW1", "Gi0/1", "R2", "Gi0/0/0", False),
        ],
        here="R1",
    )
    assert drawing == [
        "╭────────╮Gi0/0/0 ╭────────╮",
        "│  ▶ R1  │●━━━━━━●│   R2   │",
        "│ router │ Gi0/0/1│ router │",
        "╰────────╯        ╰────────╯",
        "     ● Gi0/0/2         ○ Gi0/0/0",
        "     ┃                 ╎",
        "     ● Eth0            ○ Gi0/1",
        "┌────────┐        ┏━━━━━━━━┓",
        "│  PC-A  │        ┃  SW1   ┃",
        "│   pc   │        ┃ switch ┃",
        "└────────┘        ┗━━━━━━━━┛",
    ]


def test_a_loop_goes_over_the_top() -> None:
    drawing = _draw(
        [("SW1", "switch"), ("SW2", "switch"), ("SW3", "switch")],
        [
            MapLink("SW1", "Gi0/1", "SW2", "Gi0/1"),
            MapLink("SW2", "Gi0/2", "SW3", "Gi0/2"),
            MapLink("SW3", "Gi0/1", "SW1", "Gi0/2"),
        ],
        compact=True,
    )
    assert drawing == [
        "  ┌───────────────┐",
        "  │               │",
        "┏━━━┓   ┏━━━┓   ┏━━━┓",
        "┃SW1┃───┃SW2┃───┃SW3┃",
        "┗━━━┛   ┗━━━┛   ┗━━━┛",
    ]


@pytest.mark.parametrize("compact", [False, True])
def test_no_cable_hides_another(compact: bool) -> None:
    """Loops, double cables, two uplinks and a host in two places."""
    pairs = [
        ("R1", "SW1"), ("R2", "SW1"), ("R1", "SW2"), ("R2", "SW2"), ("SW1", "SW2"),
        ("SW1", "SW2"), ("SW2", "SW3"), ("SW1", "SW3"), ("PC-A", "SW1"), ("PC-B", "SW3"),
        ("PC-B", "R1"),
    ]
    links = [MapLink(a, f"Gi0/{n}", b, f"Gi0/{n}", True) for n, (a, b) in enumerate(pairs)]
    names = {name for pair in pairs for name in pair}
    kinds = {"R": "router", "S": "switch", "P": "pc"}
    devices = [(name, kinds[name[0]]) for name in sorted(names)]
    drawing = "\n".join(_draw(devices, links, compact=compact))
    assert drawing.count("●") == 2 * len(links)
    assert all(drawing.count(name) == 1 for name in names)


def test_devices_without_cables() -> None:
    assert _draw([], []) == []
    assert "PC-A" in "\n".join(_draw([("PC-A", "pc")], []))


@pytest.mark.parametrize("path", LABS, ids=lambda path: path.stem)
def test_every_lab_fits(path: Path) -> None:
    """With port names in a window of 80 columns, and on the start screen."""
    lab = load_scenario_file(path)
    state = build_initial_state(lab)
    drawing = panels.map_text(panels.live_map(state, lab.topology.devices[0].name, 80)).plain
    assert max(map(len, drawing.splitlines())) <= 80
    assert "router" in drawing or "switch" in drawing  # not the compact one
    assert drawing.count("●") + drawing.count("○") == 2 * len(lab.topology.links)
    assert panels.lab_map(lab, 40) is not None
