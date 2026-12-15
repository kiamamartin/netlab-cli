"""``ping``: reachability worked out from the configuration, there and back."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.reachability import can_ping
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, load_scenario_file, parse_scenario
from tests.scenarios.test_golden_ccna_vlan_001 import golden_configuration

SCENARIO = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"
PC_A, GW_A = "192.168.10.10", "192.168.10.1"
PC_B, GW_B = "192.168.20.10", "192.168.20.1"


@pytest.fixture()
def state() -> NetworkState:
    state = build_initial_state(load_scenario_file(SCENARIO))
    golden_configuration(state)
    return state


def _configure(state: NetworkState, hostname: str, *commands: str) -> None:
    session = CliSession(state, hostname)
    enter = ("enable",) if hostname.startswith("PC") else ("enable", "conf t")
    for command in (*enter, *commands):
        assert session.execute(command) == "", command


def _switched(switches: int, links: list[tuple[str, str]]) -> NetworkState:
    """PC-A on the first switch, PC-B on the last, no router."""
    devices = [
        {"name": f"SW{n}", "type": "switch",
         "interfaces": [{"name": f"Gi0/{port}"} for port in range(1, 5)]}
        for n in range(1, switches + 1)
    ] + [
        {"name": name, "type": "pc", "interfaces": [{"name": "Ethernet0"}]}
        for name in ("PC-A", "PC-B")
    ]
    state = build_initial_state(parse_scenario({
        "id": "lab", "title": "Lab", "difficulty": "beginner",
        "topology": {
            "devices": devices,
            "links": [{"source": a, "destination": b} for a, b in links],
        },
        "requirements": [{
            "id": "v", "category": "c", "points": 100,
            "type": "vlan_exists", "device": "SW1", "vlan_id": 1,
        }],
    }))
    _configure(state, "PC-A", "ip address 10.0.0.1 255.255.255.0")
    _configure(state, "PC-B", "ip address 10.0.0.2 255.255.255.0")
    return state


class TestWorkingLab:
    @pytest.mark.parametrize(
        ("source", "address"),
        [
            ("PC-A", PC_A), ("PC-A", GW_A), ("PC-A", GW_B), ("PC-A", PC_B),
            ("PC-B", PC_A), ("R1", PC_A), ("R1", PC_B), ("R1", GW_A),
        ],
    )
    def test_everything_answers(
        self, state: NetworkState, source: str, address: str
    ) -> None:
        assert can_ping(state, source, address)

    @pytest.mark.parametrize("address", ["192.168.10.99", "8.8.8.8", "192.168.10.0"])
    def test_nobody_there(self, state: NetworkState, address: str) -> None:
        assert not can_ping(state, "PC-A", address)

    def test_switch_without_an_address_cannot_ping(self, state: NetworkState) -> None:
        assert not can_ping(state, "SW1", PC_A)

    def test_unconfigured_lab_is_silent(self) -> None:
        fresh = build_initial_state(load_scenario_file(SCENARIO))
        assert not can_ping(fresh, "PC-A", PC_B)

    def test_never_changes_state(self, state: NetworkState) -> None:
        before = state.model_dump(mode="json")
        can_ping(state, "PC-A", PC_B)
        can_ping(state, "PC-A", "8.8.8.8")
        assert state.model_dump(mode="json") == before


# (device, commands, does PC-A reach its gateway?, does PC-A reach PC-B?)
MISTAKES = [
    ("SW1", ["interface gi0/1", "shutdown"], False, False),
    ("SW1", ["interface gi0/3", "shutdown"], True, False),
    ("SW1", ["interface gi0/1", "switchport mode access"], False, False),
    ("SW1", ["interface gi0/1", "switchport trunk allowed vlan 10"], True, False),
    ("SW1", ["interface gi0/1", "switchport trunk allowed vlan 20"], False, False),
    ("SW1", ["interface gi0/1", "switchport trunk native vlan 10"], False, False),
    ("SW1", ["interface gi0/2", "switchport access vlan 20"], False, False),
    ("SW1", ["no vlan 10"], False, False),
    ("SW1", ["no vlan 20"], True, False),
    ("R1", ["interface gi0/0/0", "shutdown"], False, False),
    ("R1", ["interface gi0/0/0.20", "shutdown"], True, False),
    ("R1", ["interface gi0/0/0.20", "encapsulation dot1q 30"], True, False),
    ("R1", ["interface gi0/0/0.20", "no ip address"], True, False),
    ("R1", ["interface gi0/0/0.10", "ip address 192.168.10.2 255.255.255.0"], False, False),
    ("PC-A", ["ip default-gateway 192.168.10.254"], True, False),
    ("PC-A", ["ip default-gateway 172.16.0.1"], True, False),
    # PC-B hears the ping but cannot answer.
    ("PC-B", ["ip default-gateway 192.168.20.254"], True, False),
    ("PC-B", ["ip address 192.168.20.11 255.255.255.0"], True, False),
    # PC-B believes PC-A is on its own network and never uses its gateway.
    ("PC-B", ["ip address 192.168.20.10 255.255.0.0"], True, False),
]


@pytest.mark.parametrize(("device", "commands", "gateway", "far"), MISTAKES)
def test_each_mistake_breaks_what_it_should(
    state: NetworkState, device: str, commands: list[str], gateway: bool, far: bool
) -> None:
    _configure(state, device, *commands)
    assert can_ping(state, "PC-A", GW_A) is gateway
    assert can_ping(state, "PC-A", PC_B) is far


def test_no_gateway_still_reaches_the_own_network(state: NetworkState) -> None:
    state.device("PC-A").default_gateway = None  # type: ignore[attr-defined]
    assert can_ping(state, "PC-A", GW_A)
    assert not can_ping(state, "PC-A", PC_B)


class TestSwitching:
    CHAIN = [("PC-A:Ethernet0", "SW1:Gi0/1"), ("SW1:Gi0/2", "SW2:Gi0/2"),
             ("PC-B:Ethernet0", "SW2:Gi0/1")]

    def test_factory_default_switches_just_work(self) -> None:
        assert can_ping(_switched(2, self.CHAIN), "PC-A", "10.0.0.2")

    def test_vlan_across_a_trunk(self) -> None:
        state = _switched(2, self.CHAIN)
        for switch in ("SW1", "SW2"):
            _configure(state, switch, "vlan 10", "interface gi0/1",
                       "switchport mode access", "switchport access vlan 10")
        assert not can_ping(state, "PC-A", "10.0.0.2")  # the link is still VLAN 1
        for switch in ("SW1", "SW2"):
            _configure(state, switch, "interface gi0/2", "switchport mode trunk")
        assert can_ping(state, "PC-A", "10.0.0.2")

    def test_middle_switch_must_know_the_vlan(self) -> None:
        state = _switched(3, [
            ("PC-A:Ethernet0", "SW1:Gi0/1"), ("SW1:Gi0/2", "SW2:Gi0/1"),
            ("SW2:Gi0/2", "SW3:Gi0/2"), ("PC-B:Ethernet0", "SW3:Gi0/1"),
        ])
        for switch in ("SW1", "SW3"):
            _configure(state, switch, "interface gi0/1", "switchport mode access",
                       "switchport access vlan 10", "interface gi0/2",
                       "switchport mode trunk")
        _configure(state, "SW2", "interface gi0/1", "switchport mode trunk",
                   "interface gi0/2", "switchport mode trunk")
        assert not can_ping(state, "PC-A", "10.0.0.2")
        _configure(state, "SW2", "vlan 10")
        assert can_ping(state, "PC-A", "10.0.0.2")

    def test_loop_terminates(self) -> None:
        state = _switched(3, [
            ("PC-A:Ethernet0", "SW1:Gi0/1"), ("PC-B:Ethernet0", "SW3:Gi0/1"),
            ("SW1:Gi0/2", "SW2:Gi0/2"), ("SW2:Gi0/3", "SW3:Gi0/3"),
            ("SW3:Gi0/4", "SW1:Gi0/4"),
        ])
        assert can_ping(state, "PC-A", "10.0.0.2")
        assert not can_ping(state, "PC-A", "10.0.0.77")

    def test_duplicate_address_cannot_be_relied_on(self) -> None:
        state = _switched(2, self.CHAIN)
        _configure(state, "SW2", "interface vlan 1", "ip address 10.0.0.2 255.255.255.0")
        assert not can_ping(state, "PC-A", "10.0.0.2")

    def test_management_address_on_a_vlan_interface(self) -> None:
        state = _switched(2, self.CHAIN)
        _configure(state, "SW2", "interface vlan 1", "ip address 10.0.0.9 255.255.255.0")
        assert can_ping(state, "PC-A", "10.0.0.9")
        assert can_ping(state, "SW2", "10.0.0.1")
        _configure(state, "SW2", "interface vlan 1", "shutdown")
        assert not can_ping(state, "PC-A", "10.0.0.9")


class TestVirtualInterfaceState:
    """``show`` must agree with ``ping`` about interfaces without a cable."""

    def test_loopback(self, state: NetworkState) -> None:
        _configure(state, "R1", "interface loopback 0", "ip address 1.1.1.1 255.255.255.255")
        assert state.interface_is_up("R1", "Loopback0")
        assert can_ping(state, "PC-A", "1.1.1.1")
        _configure(state, "R1", "interface loopback 0", "shutdown")
        assert not state.interface_is_up("R1", "Loopback0")
        assert not can_ping(state, "PC-A", "1.1.1.1")

    def test_vlan_interface_needs_its_vlan_and_a_live_port(
        self, state: NetworkState
    ) -> None:
        _configure(state, "SW1", "interface vlan 10", "interface vlan 77")
        assert state.interface_is_up("SW1", "Vlan10")
        assert not state.interface_is_up("SW1", "Vlan77")  # no such VLAN
        _configure(state, "SW1", "vlan 77")
        assert not state.interface_is_up("SW1", "Vlan77")  # no port in it

    def test_vlan_interface_is_not_listed_as_a_port(self, state: NetworkState) -> None:
        _configure(state, "SW1", "interface vlan 10")
        assert "Vlan10" not in CliSession(state, "SW1").execute("show vlan brief")


class TestCommand:
    def test_success(self, state: NetworkState) -> None:
        assert CliSession(state, "PC-A").execute(f"ping {PC_B}") == (
            "Type escape sequence to abort.\n"
            f"Sending 5, 100-byte ICMP Echos to {PC_B}, timeout is 2 seconds:\n"
            "!!!!!\n"
            "Success rate is 100 percent (5/5)"
        )

    def test_failure_gives_no_reason(self, state: NetworkState) -> None:
        output = CliSession(state, "PC-A").execute("ping 192.168.10.99")
        assert output.splitlines()[2:] == [".....", "Success rate is 0 percent (0/5)"]

    def test_from_configuration_mode_and_after_a_rename(self, state: NetworkState) -> None:
        _configure(state, "R1", "hostname EDGE")
        session = CliSession(state, "R1")
        for command in ("enable", "conf t"):
            session.execute(command)
        assert "!!!!!" in session.execute(f"do ping {PC_A}")

    @pytest.mark.parametrize(
        ("command", "error"),
        [
            ("ping", "% Incomplete command."),
            ("ping 300.1.1.1", "% Invalid input detected at '^' marker.\n     ^"),
            ("ping PC-B", "% Invalid input detected at '^' marker.\n     ^"),
        ],
    )
    def test_mistyped(self, state: NetworkState, command: str, error: str) -> None:
        assert CliSession(state, "PC-A").execute(command).startswith(error)
