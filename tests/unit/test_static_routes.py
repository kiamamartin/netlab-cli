"""``ip route``, ``show ip route`` and the forwarding that follows from them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from netlab.ios.machine import CliSession
from netlab.network.reachability import can_ping, why_unreachable
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, parse_scenario

ROUTES = {
    "R1": ["ip route 192.168.20.0 255.255.255.0 10.0.0.2"],
    "R2": ["ip route 192.168.10.0 255.255.255.0 10.0.0.1"],
}


def _network(addresses: dict[str, str], links: list[tuple[str, str]]) -> NetworkState:
    """Routers and PCs; ``addresses`` maps ``device:interface`` to ``address/prefix``."""
    devices: dict[str, dict[str, Any]] = {}
    for ref in addresses:
        name, interface = ref.split(":")
        kind = "pc" if name.startswith("PC") else "router"
        spec = devices.setdefault(name, {"name": name, "type": kind, "interfaces": []})
        spec["interfaces"].append({"name": interface})
    return build_initial_state(parse_scenario({
        "id": "lab", "title": "Lab", "difficulty": "beginner",
        "topology": {
            "devices": list(devices.values()),
            "links": [{"source": a, "destination": b} for a, b in links],
        },
        "initial_state": {
            "interfaces": [
                {"device": ref.split(":")[0], "interface": ref.split(":")[1],
                 "ip": {"address": cidr.split("/")[0], "prefix": int(cidr.split("/")[1])}}
                for ref, cidr in addresses.items()
            ],
            "hosts": [
                {"device": ref.split(":")[0], "gateway": cidr.rsplit(".", 1)[0] + ".1"}
                for ref, cidr in addresses.items() if ref.startswith("PC")
            ],
        },
        "requirements": [{
            "id": "r", "category": "c", "points": 100, "type": "static_route",
            "device": "R1", "network": "192.168.20.0/24", "next_hop": "10.0.0.2",
        }],
    }))


@pytest.fixture()
def state() -> NetworkState:
    """PC-A - R1 = two links = R2 - PC-B, without routes."""
    return _network(
        {
            "R1:Gi0/0": "10.0.0.1/30", "R1:Gi0/1": "192.168.10.1/24",
            "R1:Gi0/2": "10.0.1.1/30",
            "R2:Gi0/0": "10.0.0.2/30", "R2:Gi0/1": "192.168.20.1/24",
            "R2:Gi0/2": "10.0.1.2/30",
            "PC-A:Ethernet0": "192.168.10.10/24", "PC-B:Ethernet0": "192.168.20.10/24",
        },
        [("R1:Gi0/0", "R2:Gi0/0"), ("R1:Gi0/2", "R2:Gi0/2"),
         ("R1:Gi0/1", "PC-A:Ethernet0"), ("R2:Gi0/1", "PC-B:Ethernet0")],
    )


def _run(state: NetworkState, router: str, *commands: str) -> str:
    """Run global configuration commands; returns the last output."""
    session = CliSession(state, router)
    output = ""
    for command in ("enable", "conf t", *commands):
        assert output == "", output
        output = session.execute(command)
    return output


def _routes(state: NetworkState, router: str = "R1") -> str:
    """The routing table without the legend."""
    return CliSession(state, router).execute("show ip route").split("\n\n", 2)[2]


def _connect(state: NetworkState) -> None:
    for router, commands in ROUTES.items():
        assert _run(state, router, *commands) == ""


class TestForwarding:
    def test_needs_a_route_in_both_directions(self, state: NetworkState) -> None:
        assert why_unreachable(state, "PC-A", "PC-B") == (
            "R1 has no interface on the network of 192.168.20.10, and no route to it"
        )
        _run(state, "R1", *ROUTES["R1"])
        assert why_unreachable(state, "PC-A", "PC-B") == (
            "PC-B cannot reply: R2 has no interface on the network of 192.168.10.10, "
            "and no route to it"
        )
        _run(state, "R2", *ROUTES["R2"])
        assert can_ping(state, "PC-A", "192.168.20.10")
        assert can_ping(state, "PC-B", "192.168.10.10")

    def test_default_routes_work_too(self, state: NetworkState) -> None:
        _run(state, "R1", "ip route 0.0.0.0 0.0.0.0 10.0.0.2")
        _run(state, "R2", "ip route 0.0.0.0 0.0.0.0 10.0.0.1")
        assert can_ping(state, "PC-A", "192.168.20.10")
        # Nobody has this network, so the defaults hand it back and forth.
        assert not can_ping(state, "PC-A", "172.16.0.1")

    def test_the_most_specific_route_wins(self, state: NetworkState) -> None:
        _connect(state)
        _run(state, "R1", "ip route 192.168.20.0 255.255.255.128 192.168.10.10")
        assert why_unreachable(state, "R1", "PC-B") == (
            "PC-A is not a router, so it cannot pass packets on"
        )

    @pytest.mark.parametrize("wrong_first", [True, False])
    def test_every_equal_route_has_to_work(
        self, state: NetworkState, wrong_first: bool
    ) -> None:
        wrong = "ip route 192.168.20.0 255.255.255.0 10.0.1.3"
        _run(state, "R1", "int gi0/2", "ip address 10.0.1.1 255.255.255.248")
        commands = [wrong, *ROUTES["R1"]] if wrong_first else [*ROUTES["R1"], wrong]
        _run(state, "R1", *commands)
        _run(state, "R2", *ROUTES["R2"])
        assert why_unreachable(state, "PC-A", "PC-B") == (
            "no device has the address 10.0.1.3, the next hop of R1"
        )
        _run(state, "R1", "no " + wrong)
        assert can_ping(state, "PC-A", "192.168.20.10")

    def test_two_good_equal_routes(self, state: NetworkState) -> None:
        _connect(state)
        _run(state, "R1", "ip route 192.168.20.0 255.255.255.0 10.0.1.2")
        assert can_ping(state, "PC-A", "192.168.20.10")

    def test_floating_route_takes_over_and_gives_back(self, state: NetworkState) -> None:
        _connect(state)
        _run(state, "R1", "ip route 192.168.20.0 255.255.255.0 10.0.1.2 10")
        _run(state, "R2", "ip route 192.168.10.0 255.255.255.0 10.0.1.1 10")
        assert "[1/0] via 10.0.0.2" in _routes(state) and "[10/0]" not in _routes(state)
        _run(state, "R1", "int gi0/0", "shutdown")
        assert "[10/0] via 10.0.1.2" in _routes(state) and "[1/0]" not in _routes(state)
        assert can_ping(state, "PC-A", "192.168.20.10")
        _run(state, "R1", "int gi0/0", "no shutdown")
        assert "[10/0]" not in _routes(state)


class TestUnusableRoutes:
    def test_shut_link(self, state: NetworkState) -> None:
        _connect(state)
        _run(state, "R1", "int gi0/0", "shutdown")
        assert "192.168.20.0" not in _routes(state)
        assert why_unreachable(state, "PC-A", "PC-B") == "R1 Gi0/0 is shut down"

    def test_next_hop_on_an_unknown_network(self, state: NetworkState) -> None:
        _run(state, "R1", "ip route 192.168.20.0 255.255.255.0 172.16.0.1")
        assert "192.168.20.0" not in _routes(state)
        assert why_unreachable(state, "PC-A", "PC-B") == (
            "the route on R1 to 192.168.20.0/24 is not used: "
            "R1 cannot reach its next hop, 172.16.0.1"
        )

    def test_next_hop_found_through_another_route(self, state: NetworkState) -> None:
        _run(state, "R1", "ip route 192.168.20.0 255.255.255.0 172.16.0.1",
             "ip route 172.16.0.0 255.255.0.0 10.0.0.2")
        _run(state, "R2", *ROUTES["R2"])
        assert "via 172.16.0.1" in _routes(state)
        assert can_ping(state, "PC-A", "192.168.20.10")

    def test_routes_that_need_each_other(self, state: NetworkState) -> None:
        _run(state, "R1", "ip route 172.16.0.0 255.255.0.0 172.17.0.1",
             "ip route 172.17.0.0 255.255.0.0 172.16.0.1",
             "ip route 172.18.0.0 255.255.0.0 172.18.0.1")
        assert "S " not in _routes(state)

    def test_a_connected_network_beats_a_static_route(self, state: NetworkState) -> None:
        _run(state, "R1", "ip route 192.168.10.0 255.255.255.0 10.0.0.2")
        assert "S " not in _routes(state)
        assert can_ping(state, "R1", "192.168.10.10")


class TestCommands:
    @pytest.mark.parametrize(
        ("command", "output"),
        [
            ("ip route", "% Incomplete command.\n   ^"),
            ("ip route 192.168.20.0 255.255.255.0",
             "% Incomplete command.\n" + " " * 35 + "^"),
            ("ip route 192.168.20.0 0.0.0.255 10.0.0.2",
             "% Invalid input detected at '^' marker.\n" + " " * 22 + "^"),
            ("ip route 192.168.20.0 255.255.255.0 10.0.0",
             "% Invalid input detected at '^' marker.\n" + " " * 36 + "^"),
            ("ip route 192.168.20.0 255.255.255.0 10.0.0.2 256",
             "% Invalid input detected at '^' marker.\n" + " " * 45 + "^"),
            ("ip route 192.168.20.5 255.255.255.0 10.0.0.2", "% Inconsistent address and mask"),
            ("ip route 192.168.20.0 255.255.255.0 10.0.0.1",
             "% Invalid next hop address (it's this router)"),
            ("ip route 192.168.20.0 255.255.255.0 224.0.0.5",
             "% Not a valid host address - 224.0.0.5"),
            ("ip route 192.168.20.0 255.255.255.0 gi0/0",
             "% Routes to an exit interface are not supported; give the next-hop address"),
            ("no ip route 192.168.20.0 255.255.255.0", "% No matching route to delete"),
        ],
    )
    def test_mistakes_change_nothing(
        self, state: NetworkState, command: str, output: str
    ) -> None:
        before = state.model_dump_json()
        assert _run(state, "R1", command) == output
        assert state.model_dump_json() == before

    def test_the_same_route_again_changes_its_distance(self, state: NetworkState) -> None:
        _run(state, "R1", *ROUTES["R1"], ROUTES["R1"][0] + " 5")
        running = CliSession(state, "R1").execute("show running-config")
        assert running.count("ip route") == 1
        assert "ip route 192.168.20.0 255.255.255.0 10.0.0.2 5" in running

    @pytest.mark.parametrize(
        ("suffix", "left"),
        [("", 0), (" 10.0.0.2", 1), (" 10.0.1.2 10", 1)],
    )
    def test_no_removes_what_it_names(
        self, state: NetworkState, suffix: str, left: int
    ) -> None:
        route = "ip route 192.168.20.0 255.255.255.0"
        _run(state, "R1", f"{route} 10.0.0.2", f"{route} 10.0.1.2 10", f"no {route}{suffix}")
        assert len(state.device("R1").static_routes) == left  # type: ignore[attr-defined]

    def test_works_from_interface_mode(self, state: NetworkState) -> None:
        assert _run(state, "R1", "int gi0/0", *ROUTES["R1"]) == ""

    def test_only_routers_have_it(self, state: NetworkState) -> None:
        assert "Invalid input" in CliSession(state, "PC-A").execute("show ip route")

    def test_pasted_back_configuration_gives_the_same_routes(
        self, state: NetworkState
    ) -> None:
        _run(state, "R1", *ROUTES["R1"], "ip route 0.0.0.0 0.0.0.0 10.0.1.2 200")
        router = state.device("R1")
        saved = list(router.static_routes)  # type: ignore[attr-defined]
        config = CliSession(state, "R1").execute("show running-config").split("!")[1]
        router.static_routes = []  # type: ignore[attr-defined]
        assert _run(state, "R1", *config.strip().splitlines()) == ""
        assert router.static_routes == saved  # type: ignore[attr-defined]


class TestSaving:
    def test_routes_survive_a_saved_session(
        self, state: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _connect(state)
        state.device("R1").copy_running_to_startup()
        save_session("lab", "R1", state)
        _snapshot, loaded = load_session("lab")
        assert loaded.model_dump_json() == state.model_dump_json()
        assert can_ping(loaded, "PC-A", "192.168.20.10")
        startup = CliSession(loaded, "R1").execute("show startup-config")
        assert ROUTES["R1"][0] in startup

    def test_sessions_saved_before_static_routes_still_load(
        self, state: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        path = save_session("lab", "R1", state)
        old = json.loads(path.read_text(encoding="utf-8"))
        for router in ("R1", "R2"):
            del old["state"]["topology"]["devices"][router]["static_routes"]
        path.write_text(json.dumps(old), encoding="utf-8")
        _snapshot, loaded = load_session("lab")
        assert loaded.model_dump_json() == state.model_dump_json()


def test_show_ip_route(state: NetworkState) -> None:
    _run(state, "R1", *ROUTES["R1"], "ip route 0.0.0.0 0.0.0.0 10.0.0.2",
         "ip route 0.0.0.0 0.0.0.0 10.0.1.2")
    assert CliSession(state, "R1").execute("sh ip ro").splitlines() == [
        "Codes: L - local, C - connected, S - static, * - candidate default",
        "",
        "Gateway of last resort is 10.0.0.2 to network 0.0.0.0",
        "",
        "S*    0.0.0.0/0 [1/0] via 10.0.0.2",
        "                [1/0] via 10.0.1.2",
        "      10.0.0.0/8 is variably subnetted, 4 subnets, 2 masks",
        "C        10.0.0.0/30 is directly connected, GigabitEthernet0/0",
        "L        10.0.0.1/32 is directly connected, GigabitEthernet0/0",
        "C        10.0.1.0/30 is directly connected, GigabitEthernet0/2",
        "L        10.0.1.1/32 is directly connected, GigabitEthernet0/2",
        "      192.168.10.0/24 is variably subnetted, 2 subnets, 2 masks",
        "C        192.168.10.0/24 is directly connected, GigabitEthernet0/1",
        "L        192.168.10.1/32 is directly connected, GigabitEthernet0/1",
        "S     192.168.20.0/24 [1/0] via 10.0.0.2",
    ]
