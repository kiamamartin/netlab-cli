"""The cables a ping is drawn on."""

from __future__ import annotations

from pathlib import Path

from netlab.cli import panels
from netlab.ios.machine import CliSession
from netlab.network.ping_path import Crossing, ping_path
from netlab.network.reachability import can_ping
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, discover_scenarios, load_scenario_file
from tests.scenarios.test_redundancy_and_switch_labs import RING, ROOTS, Part, _routes

ROOT = Path(__file__).parents[2] / "scenarios"


def _state(path: str, *parts: Part) -> NetworkState:
    state = build_initial_state(load_scenario_file(ROOT / f"{path}.yaml"))
    for device, commands in parts:
        session = CliSession(state, device)
        for command in ("enable", "conf t", *commands):
            assert session.execute(command) == "", command
    return state


def _way(crossings: tuple[Crossing, ...]) -> list[str]:
    return [crossings[0].device, *(c.far_device for c in crossings)] if crossings else []


def test_it_goes_around_a_port_that_spanning_tree_blocks() -> None:
    path = ping_path(_state("switching/ccna-stp-001", *RING), "PC-A", "192.168.10.20")
    assert _way(path.request) == ["PC-A", "SW2", "SW1", "SW3", "PC-B"]
    assert _way(path.reply) == ["PC-B", "SW3", "SW1", "SW2", "PC-A"]
    path = ping_path(_state("switching/ccna-stp-001", *RING, *ROOTS), "PC-A", "192.168.10.20")
    assert _way(path.request) == ["PC-A", "SW2", "SW3", "PC-B"]


def test_the_reply_is_lost_on_the_way_back() -> None:
    state = _state("routing/ccna-route-002", *_routes(1), _routes(2, " 10")[0])
    state.get_interface("R1", "Gi0/0/0").admin_enabled = False
    path = ping_path(state, "PC-A", "203.0.113.10")
    assert not path.answered
    assert _way(path.request) == ["PC-A", "R1", "R2", "INET"]
    assert path.request[1].port == "Gi0/0/1"
    assert _way(path.reply) == ["INET", "R2"]
    assert path.ends_at == "R2"


def test_every_ping_in_every_lab_can_be_drawn() -> None:
    """The path agrees with ``ping``, hangs together, and is on the map."""
    for _path, lab in discover_scenarios(ROOT)[0]:
        state = build_initial_state(lab)
        devices = list(state.topology.devices.values())
        cables = panels.live_map(state, devices[0].node_id, 80).cables
        targets = {i.ip_address for d in devices for i in d.interfaces.values() if i.ip_address}
        for source in devices:
            for target in targets:
                path = ping_path(state, source.node_id, str(target))
                assert path.answered == can_ping(state, source.node_id, target)
                at = source.node_id
                for crossing in (*path.request, *path.reply):
                    assert crossing.device == at
                    assert cables[crossing.device, crossing.port]
                    at = crossing.far_device
                assert at == path.ends_at
