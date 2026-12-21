"""OSPF between areas: area border routers, O IA routes, and areas cut off from area 0."""

from __future__ import annotations

from ipaddress import IPv4Network
from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.ospf import is_area_border, ospf_routes
from netlab.network.reachability import why_unreachable
from netlab.network.routing import routing_table
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "routing" / "ccna-ospf-002.yaml"
)
R2 = ["router ospf 1", "router-id 2.2.2.2", "network 10.1.12.0 0.0.0.3 area 1",
      "network 10.0.23.0 0.0.0.3 area 0"]
R3 = ["router ospf 1", "router-id 3.3.3.3", "network 10.0.23.0 0.0.0.3 area 0",
      "network 10.2.34.0 0.0.0.3 area 2"]
R4 = ["router ospf 1", "network 10.2.34.0 0.0.0.3 area 2"]


@pytest.fixture()
def lab() -> NetworkState:
    return build_initial_state(LAB)


@pytest.fixture()
def solved(lab: NetworkState) -> NetworkState:
    for device, lines in (("R2", R2), ("R3", R3), ("R4", R4)):
        _configure(lab, device, *lines)
    return lab


def _configure(state: NetworkState, device: str, *commands: str) -> None:
    session = CliSession(state, device)
    outputs = [session.execute(c) for c in ("enable", "conf t", *commands)][2:]
    assert outputs == [""] * len(commands), outputs


def _routes(state: NetworkState, device: str) -> dict[str, tuple[str, int, bool]]:
    """network -> (next hop, metric, inter-area)."""
    return {
        str(route.network): (str(route.next_hop), route.metric, route.inter_area)
        for route in ospf_routes(state, state.device(device))  # type: ignore[arg-type]
    }


def _show(state: NetworkState, device: str, command: str) -> str:
    return CliSession(state, device).execute(command)


class TestAreaBorderRouters:
    def test_who_is_one(self, solved: NetworkState) -> None:
        assert [name for name in ("R1", "R2", "R3", "R4")
                if is_area_border(solved, solved.device(name))] == ["R2", "R3"]  # type: ignore[arg-type]

    def test_two_areas_without_the_backbone_make_no_border(self, lab: NetworkState) -> None:
        _configure(lab, "R2", "router ospf 1", "network 10.0.0.0 0.255.255.255 area 1")
        _configure(lab, "R3", "router ospf 1", "network 10.0.23.0 0.0.0.3 area 1",
                   "network 10.2.34.0 0.0.0.3 area 2")
        _configure(lab, *["R4", *R4])
        assert not is_area_border(lab, lab.device("R3"))  # type: ignore[arg-type]
        assert "172.16.2.0/24" not in _routes(lab, "R1")
        assert why_unreachable(lab, "PC-A", "SRV1") == (
            "R1 has no route to 172.16.2.100: R4 Gi0/0/1 is in area 2, which does not touch "
            "area 0: no router is in both, so its networks stay in area 2"
        )

    def test_show_ip_protocols(self, solved: NetworkState) -> None:
        shown = _show(solved, "R3", "show ip protocols").splitlines()
        assert shown[2:4] == [
            "  It is an area border router",
            "  Number of areas in this router is 2: area 0, area 2",
        ]
        assert "area border" not in _show(solved, "R1", "show ip protocols")


class TestInterAreaRoutes:
    def test_costs_add_up_across_areas(self, solved: NetworkState) -> None:
        assert _routes(solved, "R1") == {
            "10.0.23.0/30": ("10.1.12.2", 2, True),
            "10.2.34.0/30": ("10.1.12.2", 3, True),
            "172.16.2.0/24": ("10.1.12.2", 4, True),
        }
        assert _routes(solved, "R2")["192.168.1.0/24"] == ("10.1.12.1", 2, False)
        assert _routes(solved, "R2")["172.16.2.0/24"] == ("10.0.23.2", 3, True)

    def test_a_cost_counts_on_the_way(self, solved: NetworkState) -> None:
        _configure(solved, "R2", "int g0/0/1", "ip ospf cost 10")
        assert _routes(solved, "R1")["172.16.2.0/24"] == ("10.1.12.2", 13, True)

    def test_show_ip_route(self, solved: NetworkState) -> None:
        shown = _show(solved, "R4", "show ip route").splitlines()
        assert "       O - OSPF, IA - OSPF inter area, E2 - OSPF external type 2" in shown
        assert ["O", "IA", "192.168.1.0/24", "[110/4]", "via", "10.2.34.1,",
                "GigabitEthernet0/0/0"] in [line.split() for line in shown]
        assert why_unreachable(solved, "PC-A", "SRV1") is None

    def test_a_default_route_reaches_other_areas(self, solved: NetworkState) -> None:
        _configure(solved, "R4", "ip route 0.0.0.0 0.0.0.0 172.16.2.100", "router ospf 1",
                   "default-information originate")
        default = [
            route for route in routing_table(solved, solved.device("R1"))  # type: ignore[arg-type]
            if route.network == IPv4Network("0.0.0.0/0")
        ]
        hops = [(str(r.next_hop), r.external) for r in default]  # type: ignore[union-attr]
        assert hops == [("10.1.12.2", True)]
        assert "O*E2" in _show(solved, "R1", "show ip route")

    def test_a_backbone_router_inside_learns_everything(self, solved: NetworkState) -> None:
        """A router only in area 0 hears every other area from the area border routers."""
        _configure(solved, "R3", "router ospf 1", "network 10.2.34.0 0.0.0.3 area 0")
        _configure(solved, "R4", "router ospf 1", "network 10.2.34.0 0.0.0.3 area 0")
        assert _routes(solved, "R3")["192.168.1.0/24"] == ("10.0.23.1", 3, True)
        assert _routes(solved, "R1")["172.16.2.0/24"] == ("10.1.12.2", 4, True)
