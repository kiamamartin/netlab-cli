"""Full marks need a network that carries traffic, judged on real subnets."""

from __future__ import annotations

import pytest
from tests.scenarios.test_golden_ccna_vlan_001 import golden_configuration

from netlab.core.enums import LinkStatus
from netlab.devices.interface import Interface
from netlab.grading import grade
from netlab.grading.checks import check_host_ip, check_ip_address
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, load_scenario_file
from netlab.scenarios.schema import HostIpRequirement, IpAddressRequirement, Scenario


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    return load_scenario_file("scenarios/vlan/ccna-vlan-001.yaml")


@pytest.fixture()
def state(scenario: Scenario) -> NetworkState:
    state = build_initial_state(scenario)
    golden_configuration(state)
    return state


def _shut(state: NetworkState, *ports: tuple[str, str]) -> None:
    for hostname, name in ports:
        state.get_interface(hostname, name).admin_enabled = False


def _partials(scenario: Scenario, state: NetworkState) -> dict[str, str]:
    assessment = grade(scenario, state)
    # A dead link also cuts PC-A off from PC-B; nothing else fails outright.
    assert [r.requirement_id for r in assessment.failed_checks] == ["pc-a-reaches-pc-b"]
    return {result.requirement_id: result.detail for result in assessment.partial_checks}


class TestDownLinksEarnHalf:
    def test_router_uplink(self, scenario: Scenario, state: NetworkState) -> None:
        _shut(state, ("R1", "Gi0/0/0"))
        assert _partials(scenario, state) == {
            "sw1-gi0-1-trunk":
                "the other end of the link, R1 GigabitEthernet0/0/0, is shut down",
            "r1-subif-10-ip": "GigabitEthernet0/0/0 is shut down; configure: no shutdown",
            "r1-subif-20-ip": "GigabitEthernet0/0/0 is shut down; configure: no shutdown",
        }

    def test_access_port(self, scenario: Scenario, state: NetworkState) -> None:
        _shut(state, ("SW1", "Gi0/2"))
        assert _partials(scenario, state) == {
            "sw1-gi0-2-access-vlan10":
                "GigabitEthernet0/2 is shut down; configure: no shutdown",
            "pc-a-ip": "the other end of the link, SW1 GigabitEthernet0/2, is shut down",
        }

    def test_failed_cable(self, scenario: Scenario, state: NetworkState) -> None:
        link = state.link_for("PC-B", "Ethernet0")
        assert link is not None
        link.status = LinkStatus.DOWN
        assert _partials(scenario, state) == {
            "sw1-gi0-3-access-vlan20": "the link is down",
            "pc-b-ip": "the link is down",
        }

    def test_everything_shut(self, scenario: Scenario, state: NetworkState) -> None:
        _shut(state, ("R1", "Gi0/0/0"), *(("SW1", f"Gi0/{n}") for n in (1, 2, 3)))
        assert grade(scenario, state).earned_points == 66


def test_second_pc_needs_its_gateway(scenario: Scenario, state: NetworkState) -> None:
    state.device("PC-B").default_gateway = None  # type: ignore[attr-defined]
    assessment = grade(scenario, state)
    assert [r.requirement_id for r in assessment.failed_checks] == [
        "pc-b-gateway", "pc-a-reaches-pc-b",
    ]
    assert assessment.earned_points == 87


class TestAddressChecks:
    @staticmethod
    def _check(state: NetworkState, actual: tuple[str, int] | None, wanted: tuple[str, int]):
        interface = state.get_interface("R1", "Gi0/0/0")
        if actual is not None:
            interface.set_ip(*actual)
        return check_ip_address(
            state,
            IpAddressRequirement(
                id="x", category="c", points=10, device="R1",
                interface="Gi0/0/0", address=wanted[0], prefix=wanted[1],
            ),
        )

    @pytest.mark.parametrize(
        ("actual", "wanted", "fraction"),
        [
            (("10.0.0.5", 30), ("10.0.0.1", 30), 0.0),  # same /24, other /30
            (("10.0.0.2", 30), ("10.0.0.1", 30), 0.5),
            (("10.0.5.1", 16), ("10.0.0.1", 16), 0.5),  # other /24, same /16
            (("10.1.0.1", 16), ("10.0.0.1", 16), 0.0),
        ],
    )
    def test_same_subnet_uses_the_real_prefix(
        self, state: NetworkState, actual: tuple[str, int], wanted: tuple[str, int],
        fraction: float,
    ) -> None:
        assert self._check(state, actual, wanted).earned_fraction == fraction

    def test_wrong_address_on_a_shut_port_earns_nothing(self, state: NetworkState) -> None:
        _shut(state, ("R1", "Gi0/0/0"))
        outcome = self._check(state, ("172.16.0.1", 24), ("10.0.0.1", 24))
        assert outcome.earned_fraction == 0.0

    def test_hints_give_the_real_mask(self, state: NetworkState) -> None:
        assert self._check(state, None, ("10.0.0.1", 30)).detail == (
            "Configure: ip address 10.0.0.1 255.255.255.252"
        )
        state.get_interface("PC-A", "Ethernet0").clear_ip()
        outcome = check_host_ip(
            state,
            HostIpRequirement(
                id="x", category="c", points=1, device="PC-A",
                interface="Ethernet0", address="10.0.0.1", prefix=16,
            ),
        )
        assert outcome.detail == "Configure from EXEC: ip address 10.0.0.1 255.255.0.0"

    @pytest.mark.parametrize("name", ["Loopback0", "Vlan10"])
    def test_interfaces_without_a_cable_are_not_penalised(
        self, state: NetworkState, name: str
    ) -> None:
        interface = state.device("R1").add_interface(Interface(name=name))
        interface.set_ip("10.0.0.1", 24)
        outcome = check_ip_address(
            state,
            IpAddressRequirement(
                id="x", category="c", points=1, device="R1",
                interface=name, address="10.0.0.1", prefix=24,
            ),
        )
        assert outcome.passed
