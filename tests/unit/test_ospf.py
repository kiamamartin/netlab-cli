"""OSPF: neighbours, shortest paths, reasons, commands and output."""

from __future__ import annotations

from ipaddress import IPv4Address
from pathlib import Path

import pytest

from netlab.devices.interface import Interface
from netlab.ios.machine import CliSession
from netlab.network.ospf import interface_cost, neighbors, router_id, why_not_neighbors
from netlab.network.reachability import can_ping, why_unreachable
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "routing" / "ccna-ospf-001.yaml"
)
INVALID = "% Invalid input detected at '^' marker."
EVERYTHING = ["router ospf 1", "network 0.0.0.0 255.255.255.255 area 0"]
R1_TO_R2, R1_TO_R3 = "int gi0/0/0", "int gi0/0/1"


@pytest.fixture()
def state() -> NetworkState:
    return build_initial_state(LAB)


@pytest.fixture()
def running(state: NetworkState) -> NetworkState:
    """OSPF everywhere, with the line between R1 and R3 made expensive."""
    for router in ("R1", "R2", "R3"):
        _configure(state, router, *EVERYTHING)
    for router in ("R1", "R3"):
        _configure(state, router, "int gi0/0/1", "ip ospf cost 10")
    return state


def _configure(state: NetworkState, device: str, *commands: str) -> CliSession:
    session = CliSession(state, device)
    for command in ("enable", "conf t", *commands):
        assert session.execute(command) == "", command
    return session


def _show(state: NetworkState, device: str, command: str) -> str:
    return CliSession(state, device).execute(command)


def _ospf(state: NetworkState, router: str) -> dict[str, list[str]]:
    """Learned routes: network -> what follows it, one entry per path."""
    found: dict[str, list[str]] = {}
    network = ""
    for line in _show(state, router, "show ip route").splitlines():
        words = line.split()
        if words and words[0].startswith("O") and "/" in words[1]:
            network = words[1]
            found[network] = [" ".join(words[2:5]).rstrip(",")]
        elif line.startswith(" " * 12) and words[0].startswith("[110/"):
            found[network].append(" ".join(words[:3]).rstrip(","))
    return found


def _names(state: NetworkState, router: str) -> list[str]:
    return [n.router.node_id for n in neighbors(state, state.device(router))]  # type: ignore[arg-type]


def _why(state: NetworkState, one: str, other: str) -> str | None:
    return why_not_neighbors(state, state.device(one), state.device(other))  # type: ignore[arg-type]


class TestRoutes:
    def test_the_cheapest_path_wins(self, running: NetworkState) -> None:
        assert _ospf(running, "R1") == {
            "10.0.23.0/30": ["[110/2] via 10.0.12.2"],
            "192.168.20.0/24": ["[110/2] via 10.0.12.2"],
            "192.168.30.0/24": ["[110/3] via 10.0.12.2"],
        }
        assert can_ping(running, "PC-A", "192.168.30.10")

    def test_equal_paths_share(self, running: NetworkState) -> None:
        _configure(running, "R1", R1_TO_R3, "ip ospf cost 2")
        assert _ospf(running, "R1")["192.168.30.0/24"] == [
            "[110/3] via 10.0.12.2", "[110/3] via 10.0.13.2",
        ]

    def test_the_backup_takes_over_and_steps_back(self, running: NetworkState) -> None:
        session = _configure(running, "R2", "int gi0/0/0", "shutdown")
        assert _ospf(running, "R1")["192.168.30.0/24"] == ["[110/11] via 10.0.13.2"]
        assert can_ping(running, "PC-A", "192.168.30.10")
        session.execute("no shutdown")
        assert _ospf(running, "R1")["192.168.30.0/24"] == ["[110/3] via 10.0.12.2"]

    def test_a_static_route_is_preferred_unless_it_is_a_backup(
        self, running: NetworkState
    ) -> None:
        route = "ip route 192.168.30.0 255.255.255.0 10.0.13.2"
        session = _configure(running, "R1", f"{route} 200")
        assert "192.168.30.0/24" in _ospf(running, "R1")
        session.execute(route)
        assert "192.168.30.0/24" not in _ospf(running, "R1")
        assert "[1/0] via 10.0.13.2" in _show(running, "R1", "show ip route")

    def test_a_static_next_hop_may_be_learned(self, running: NetworkState) -> None:
        _configure(running, "R1", "ip route 172.16.0.0 255.255.0.0 10.0.23.2")
        assert "[1/0] via 10.0.23.2" in _show(running, "R1", "show ip route")

    def test_loopbacks_are_single_addresses(self, running: NetworkState) -> None:
        _configure(running, "R3", "int loopback0", "ip address 3.3.3.3 255.255.255.0")
        assert _ospf(running, "R1")["3.3.3.3/32"] == ["[110/3] via 10.0.12.2"]
        assert can_ping(running, "PC-A", "3.3.3.3")

    def test_passive_networks_are_still_advertised(self, running: NetworkState) -> None:
        _configure(running, "R3", "router ospf 1", "passive-interface gi0/0/2")
        assert "192.168.30.0/24" in _ospf(running, "R1")

    def test_costs(self) -> None:
        for name, cost in (("Gi0/0", 1), ("Fa0/0", 1), ("Ethernet0", 10), ("Serial0/0", 64)):
            assert interface_cost(Interface(name=name)) == cost


class TestDefaultRoute:
    def test_passed_on_while_there_is_one(self, running: NetworkState) -> None:
        session = _configure(
            running, "R3", "router ospf 1", "default-information originate"
        )
        assert "0.0.0.0/0" not in _ospf(running, "R1")
        session.execute("ip route 0.0.0.0 0.0.0.0 192.168.30.10")
        assert _ospf(running, "R1")["0.0.0.0/0"] == ["[110/1] via 10.0.12.2"]
        shown = _show(running, "R1", "show ip route")
        assert "O*E2  0.0.0.0/0" in shown
        assert "Gateway of last resort is 10.0.12.2" in shown
        session.execute("int gi0/0/2")
        session.execute("shutdown")
        assert "0.0.0.0/0" not in _ospf(running, "R1")

    def test_always(self, running: NetworkState) -> None:
        _configure(running, "R3", "router ospf 1", "default-information originate always")
        assert "0.0.0.0/0" in _ospf(running, "R1")
        assert "0.0.0.0/0" not in _ospf(running, "R3")


class TestNeighbours:
    def test_everyone(self, running: NetworkState) -> None:
        assert [_names(running, r) for r in ("R1", "R2", "R3")] == [
            ["R2", "R3"], ["R1", "R3"], ["R2", "R1"],
        ]

    @pytest.mark.parametrize(
        ("commands", "reason"),
        [
            (["no router ospf 1"], "R1 does not run OSPF"),
            (["router ospf 1", "no network 0.0.0.0 255.255.255.255 area 0"],
             "no network statement on R1 covers Gi0/0/0"),
            (["router ospf 1", "passive-interface gi 0/0/0"],
             "R1 Gi0/0/0 is a passive interface"),
            (["router ospf 1", "network 10.0.12.0 0.0.0.3 area 5"],
             "R1 Gi0/0/0 is in area 5, but R2 Gi0/0/0 is in area 0"),
            ([R1_TO_R2, "ip address 10.0.12.1 255.255.255.0"],
             "R1 Gi0/0/0 (10.0.12.1/24) and R2 Gi0/0/0 (10.0.12.2/30) do not share a network"),
            (["router ospf 1", "router-id 192.168.20.1"],
             "both have the router ID 192.168.20.1"),
            (["access-list 100 permit icmp any any", R1_TO_R2, "ip access-group 100 in"],
             "access list 100 (in on R1 Gi0/0/0) stops OSPF"),
            ([R1_TO_R2, "shutdown"], "R1 and R2 have no working link with addresses"),
        ],
    )
    def test_what_keeps_them_apart(
        self, running: NetworkState, commands: list[str], reason: str
    ) -> None:
        _configure(running, "R1", *commands)
        assert "R2" not in _names(running, "R1")
        assert "R1" not in _names(running, "R2")
        assert _why(running, "R1", "R2") == reason

    def test_an_access_list_can_permit_ospf(self, running: NetworkState) -> None:
        _configure(running, "R1", "access-list 100 permit ospf any any", R1_TO_R2,
                   "ip access-group 100 in")
        assert _why(running, "R1", "R2") is None

    def test_router_id_prefers_configured_then_loopback_then_highest(
        self, running: NetworkState
    ) -> None:
        router = running.device("R1")

        def current() -> IPv4Address | None:
            return router_id(running, router)  # type: ignore[arg-type]

        assert str(current()) == "192.168.10.1"
        session = _configure(running, "R1", "int lo0", "ip address 1.1.1.1 255.255.255.255")
        assert str(current()) == "1.1.1.1"
        session.execute("router ospf 1")
        session.execute("router-id 9.9.9.9")
        assert str(current()) == "9.9.9.9"
        session.execute("no router-id")
        assert str(current()) == "1.1.1.1"


class TestReasons:
    def test_a_broken_ping_names_the_neighbours(self, running: NetworkState) -> None:
        _configure(running, "R2", "router ospf 1", "passive-interface gi0/0/1")
        _configure(running, "R1", R1_TO_R3, "shutdown")
        assert why_unreachable(running, "PC-A", "SRV1") == (
            "R1 has no route to 192.168.30.10: R2 and R3 are not OSPF neighbours: "
            "R2 Gi0/0/1 is a passive interface"
        )

    def test_a_network_nobody_advertises(self, running: NetworkState) -> None:
        _configure(running, "R3", "router ospf 1", "network 10.0.0.0 0.0.255.255 area 0",
                   "no network 0.0.0.0 255.255.255.255 area 0")
        assert why_unreachable(running, "PC-A", "SRV1") == (
            "R1 has no route to 192.168.30.10: no network statement on R3 covers Gi0/0/2"
        )

    def test_a_line_that_is_down(self, running: NetworkState) -> None:
        _configure(running, "R3", "int gi0/0/0", "shutdown", "int gi0/0/1", "shutdown")
        assert "is shut down" in (why_unreachable(running, "PC-A", "SRV1") or "")

    def test_routes_between_areas_are_not_claimed(self, running: NetworkState) -> None:
        _configure(running, "R3", "router ospf 1", "network 192.168.30.0 0.0.0.255 area 3")
        assert "192.168.30.0/24" not in _ospf(running, "R1")
        assert why_unreachable(running, "PC-A", "SRV1") == (
            "R1 has no route to 192.168.30.10: R3 Gi0/0/2 is in area 3, which R1 is not in, "
            "and NetLab has no routes between areas"
        )

    def test_a_default_route_that_is_not_passed_on(self, running: NetworkState) -> None:
        """The line to a router outside OSPF is no broken neighbour relation."""
        _configure(running, "R3", "no router ospf 1")
        for router, link in (("R1", "10.0.13.1"), ("R2", "10.0.23.1")):
            _configure(running, router, "router ospf 1",
                       "no network 0.0.0.0 255.255.255.255 area 0",
                       "network 10.0.12.0 0.0.0.3 area 0", "network 192.168.0.0 0.0.255.255 area 0")
            assert link not in _show(running, router, "show ip ospf interface brief")
        plain = "R1 has no interface on the network of 192.168.30.10, and no route to it"
        assert why_unreachable(running, "PC-A", "SRV1") == plain
        _configure(running, "R2", "ip route 0.0.0.0 0.0.0.0 10.0.99.1")
        assert why_unreachable(running, "PC-A", "SRV1") == plain  # passing it on would not help
        _configure(running, "R2", "no ip route 0.0.0.0 0.0.0.0 10.0.99.1",
                   "ip route 0.0.0.0 0.0.0.0 10.0.23.2")
        assert why_unreachable(running, "PC-A", "SRV1") == (
            "R1 has no route to 192.168.30.10: R2 has a default route, but does not pass it on "
            "by OSPF (default-information originate)"
        )
        _configure(running, "R2", "router ospf 1", "default-information originate")
        assert (why_unreachable(running, "PC-A", "SRV1") or "").startswith("SRV1 cannot reply")

    def test_a_router_that_was_forgotten(self, running: NetworkState) -> None:
        _configure(running, "R3", "no router ospf 1")
        assert (why_unreachable(running, "PC-A", "SRV1") or "").endswith("R3 does not run OSPF")

    def test_without_ospf_nothing_changes(self, state: NetworkState) -> None:
        assert why_unreachable(state, "PC-A", "SRV1") == (
            "R1 has no interface on the network of 192.168.30.10, and no route to it"
        )


class TestCommands:
    @pytest.mark.parametrize(
        ("command", "output"),
        [
            ("network 10.0.0.0 255.255.255.0 area 0", f"{INVALID}\n{' ' * 17}^"),
            ("network 10.0.0.0 0.0.0.255", "% Incomplete command."),
            ("network 10.0.0.0 0.0.0.255 area x", f"{INVALID}\n{' ' * 32}^"),
            ("network 10.0.0.0 0.0.0.255 zone 0", f"{INVALID}\n{' ' * 27}^"),
            ("no network 1.0.0.0 0.0.0.255 area 0", "% No matching network statement"),
            ("router-id 0.0.0.0", INVALID),
            ("passive-interface gi9/9", "%"),
            ("default-information originate never", INVALID),
            ("router ospf 2", "% OSPF 1 is running; only one process is supported"),
            ("router ospf 0", INVALID),
            ("no router ospf 2", "% OSPF 2 is not running"),
        ],
    )
    def test_mistakes_change_nothing(
        self, state: NetworkState, command: str, output: str
    ) -> None:
        session = _configure(state, "R1", "router ospf 1")
        assert session.prompt() == "R1(config-router)#"
        before = state.model_dump_json()
        assert session.execute(command).startswith(output)
        assert state.model_dump_json() == before
        assert session.prompt() == "R1(config-router)#"

    @pytest.mark.parametrize("cost", ["0", "65536", "x"])
    def test_cost_has_limits(self, state: NetworkState, cost: str) -> None:
        session = _configure(state, "R1", R1_TO_R2)
        assert session.execute(f"ip ospf cost {cost}").startswith(INVALID)

    def test_network_still_works_in_a_dhcp_pool(self, state: NetworkState) -> None:
        _configure(state, "R1", "router ospf 1", "network 10.0.0.0 0.0.0.255 area 0",
                   "ip dhcp pool A", "network 10.9.0.0 255.255.0.0")
        router = state.device("R1")
        assert str(router.dhcp_pools["A"].network) == "10.9.0.0/16"  # type: ignore[attr-defined]
        assert len(router.ospf.networks) == 1  # type: ignore[attr-defined]

    def test_the_process_can_be_deleted_while_open(self, state: NetworkState) -> None:
        session = _configure(state, "R1", "router ospf 1", "no router ospf 1")
        session.execute("router ospf 7")
        assert session.execute("network 10.0.0.0 0.0.0.255 area 0") == ""

    def test_only_on_routers(self, state: NetworkState) -> None:
        session = CliSession(state, "PC-A")
        assert session.execute("show ip ospf neighbor").startswith(INVALID)


class TestOutput:
    def test_neighbours(self, running: NetworkState) -> None:
        rows = _show(running, "R1", "sh ip ospf nei").splitlines()
        assert [row.split() for row in rows[1:]] == [
            ["192.168.20.1", "1", "FULL/DR", "10.0.12.2", "GigabitEthernet0/0/0"],
            ["192.168.30.1", "1", "FULL/DR", "10.0.13.2", "GigabitEthernet0/0/1"],
        ]

    def test_interfaces(self, running: NetworkState) -> None:
        rows = _show(running, "R1", "sh ip ospf int br").splitlines()
        assert [row.split() for row in rows[1:]] == [
            ["Gi0/0/0", "1", "0", "10.0.12.1/30", "1", "BDR", "1/1"],
            ["Gi0/0/1", "1", "0", "10.0.13.1/30", "10", "BDR", "1/1"],
            ["Gi0/0/2", "1", "0", "192.168.10.1/24", "1", "DR", "0/0"],
        ]

    def test_protocols(self, running: NetworkState) -> None:
        assert _show(running, "PC-A", "show ip protocols").startswith(INVALID)
        _configure(running, "R1", "router ospf 1", "passive-interface gi0/0/2")
        shown = _show(running, "R1", "sh ip prot")
        assert 'Routing Protocol is "ospf 1"' in shown
        assert "    0.0.0.0 255.255.255.255 area 0" in shown
        assert "Passive Interface(s):\n    GigabitEthernet0/0/2" in shown

    def test_without_ospf(self, state: NetworkState) -> None:
        assert _show(state, "R1", "show ip protocols") == "No routing protocol is running."
        assert "OSPF" not in _show(state, "R1", "show ip route")

    def test_pasting_the_running_config_back(self, state: NetworkState) -> None:
        _configure(state, "R1", "int lo0", "ip address 1.1.1.1 255.255.255.255", R1_TO_R3,
                   "ip ospf cost 10", "router ospf 5", "router-id 1.1.1.1",
                   "passive-interface gi0/0/2", "network 10.0.0.0 0.0.255.255 area 0",
                   "network 1.1.1.1 0.0.0.0 area 0", "default-information originate always")
        config = _show(state, "R1", "show running-config").split("!")[1].strip().splitlines()
        other = build_initial_state(LAB)
        _configure(other, "R1", *config)
        assert other.model_dump_json() == state.model_dump_json()

    def test_saved_and_loaded(
        self, running: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        save_session("lab", "R1", running)
        _snapshot, loaded = load_session("lab")
        assert _ospf(loaded, "R1") == _ospf(running, "R1")
