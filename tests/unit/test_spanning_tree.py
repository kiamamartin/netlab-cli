"""Spanning tree: root, port roles, PortFast, BPDU guard and the commands."""

from __future__ import annotations

import random
import re

import pytest

from netlab.ios.machine import CliSession
from netlab.network.reachability import why_unreachable
from netlab.network.spanning_tree import blocked_vlans, spanning_tree
from netlab.network.state import NetworkState
from netlab.scenarios import build_initial_state, parse_scenario
from tests.unit.test_scenario_loader import minimal_scenario_dict

INVALID = "% Invalid input detected at '^' marker."
Cable = tuple[str, str]


def _lab(switches: dict[str, list[str]], hosts: list[str], cables: list[Cable]) -> NetworkState:
    data = minimal_scenario_dict()
    data.pop("initial_state", None)
    data["topology"] = {
        "devices": [
            {"name": name, "type": "switch", "interfaces": [{"name": port} for port in ports]}
            for name, ports in switches.items()
        ] + [{"name": h, "type": "pc", "interfaces": [{"name": "Ethernet0"}]} for h in hosts],
        "links": [{"source": a, "destination": b} for a, b in cables],
    }
    first = next(iter(switches))
    data["requirements"] = [{
        "id": "x", "category": "x", "description": "x", "points": 100,
        "type": "vlan_exists", "device": first, "vlan_id": 10,
    }]
    return build_initial_state(parse_scenario(data))


def _configure(state: NetworkState, device: str, *commands: str) -> CliSession:
    session = CliSession(state, device)
    for command in ("enable", "conf t", *commands):
        assert session.execute(command) == "", command
    return session


def _show(state: NetworkState, device: str, command: str) -> str:
    return CliSession(state, device).execute(command)


def _trunk(*ports: str) -> list[str]:
    return [line for port in ports for line in (f"int {port}", "switchport mode trunk")]


def _roles(state: NetworkState, device: str, vlan: int = 10) -> dict[str, str]:
    tree = spanning_tree(state, state.device(device), vlan)  # type: ignore[arg-type]
    assert tree is not None
    return {port.interface.short_name: port.role for port in tree.ports}


def _root(state: NetworkState, device: str, vlan: int = 10) -> str:
    tree = spanning_tree(state, state.device(device), vlan)  # type: ignore[arg-type]
    assert tree is not None
    return tree.root_switch


@pytest.fixture()
def triangle() -> NetworkState:
    """Three switches joined in a ring by trunks, with a PC in VLAN 10 on two of them."""
    state = _lab(
        {name: ["Gi0/1", "Gi0/2", "Gi0/3"] for name in ("SW1", "SW2", "SW3")},
        ["PC-A", "PC-B"],
        [("SW1:Gi0/1", "SW2:Gi0/1"), ("SW1:Gi0/2", "SW3:Gi0/1"), ("SW2:Gi0/2", "SW3:Gi0/2"),
         ("SW2:Gi0/3", "PC-A:Ethernet0"), ("SW3:Gi0/3", "PC-B:Ethernet0")],
    )
    for name in ("SW1", "SW2", "SW3"):
        _configure(state, name, "vlan 10", *_trunk("gi0/1", "gi0/2"))
    for name in ("SW2", "SW3"):
        _configure(state, name, "int gi0/3", "switchport mode access", "switchport access vlan 10")
    for number, name in enumerate(("PC-A", "PC-B"), start=1):
        CliSession(state, name).execute(f"ip address 10.0.0.{number} 255.255.255.0")
    return state


class TestTree:
    def test_the_first_switch_wins_by_default(self, triangle: NetworkState) -> None:
        assert {_root(triangle, name) for name in ("SW1", "SW2", "SW3")} == {"SW1"}
        assert _roles(triangle, "SW1") == {"Gi0/1": "Desg", "Gi0/2": "Desg"}
        assert _roles(triangle, "SW2") == {"Gi0/1": "Root", "Gi0/2": "Desg", "Gi0/3": "Desg"}
        assert _roles(triangle, "SW3") == {"Gi0/1": "Root", "Gi0/2": "Altn", "Gi0/3": "Desg"}

    def test_the_lowest_priority_wins_in_its_vlan_only(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW3", "spanning-tree vlan 10 priority 4096")
        assert _root(triangle, "SW1", 10) == "SW3"
        assert _root(triangle, "SW1", 1) == "SW1"
        assert _roles(triangle, "SW2")["Gi0/1"] == "Altn"

    def test_the_backup_takes_over(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW1", "int gi0/2", "shutdown")
        assert _roles(triangle, "SW3") == {"Gi0/2": "Root", "Gi0/3": "Desg"}
        assert why_unreachable(triangle, "PC-A", "PC-B") is None

    def test_cost_moves_the_root_port(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW3", "int gi0/1", "spanning-tree cost 100")
        assert _roles(triangle, "SW3")["Gi0/2"] == "Root"
        # SW3 is now 8 away, so SW1's port to it stays the better one.
        assert _roles(triangle, "SW3")["Gi0/1"] == "Altn"

    def test_cost_for_one_vlan_goes_first(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW3", "int gi0/1", "spanning-tree cost 5",
                   "spanning-tree vlan 10 cost 100")
        assert _roles(triangle, "SW3", 10)["Gi0/2"] == "Root"
        assert _roles(triangle, "SW3", 1)["Gi0/1"] == "Root"

    def test_a_vlan_that_is_not_allowed_takes_another_way(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW1", "int gi0/2", "switchport trunk allowed vlan 1")
        assert _roles(triangle, "SW3", 10)["Gi0/2"] == "Root"
        assert _roles(triangle, "SW3", 1)["Gi0/1"] == "Root"

    def test_two_cables_between_two_switches(self) -> None:
        ports = ["Gi0/2", "Gi0/10"]
        state = _lab({"SW1": ports, "SW2": ports}, [],
                     [("SW1:Gi0/2", "SW2:Gi0/10"), ("SW1:Gi0/10", "SW2:Gi0/2")])
        # The neighbour's lowest port number decides, and 2 comes before 10.
        assert _roles(state, "SW2", 1) == {"Gi0/2": "Altn", "Gi0/10": "Root"}

    def test_a_cable_back_into_the_same_switch(self) -> None:
        state = _lab({"SW1": ["Gi0/1", "Gi0/2"]}, [], [("SW1:Gi0/1", "SW1:Gi0/2")])
        assert _roles(state, "SW1", 1) == {"Gi0/1": "Desg", "Gi0/2": "Back"}

    def test_different_native_vlans_share_a_tree(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW1", "int gi0/1", "switchport trunk native vlan 20",
                   "switchport trunk allowed vlan 20")
        _configure(triangle, "SW2", "int gi0/1", "switchport trunk allowed vlan 1")
        _configure(triangle, "SW1", "spanning-tree vlan 20 priority 0")
        tree = spanning_tree(triangle, triangle.device("SW2"), 1)  # type: ignore[arg-type]
        assert tree is not None
        assert tree.root[0] == 20  # priority 0 of VLAN 20, heard in VLAN 1

    def test_random_networks_become_trees(self) -> None:
        """Forwarding links join everything that has a cable, and never in a ring."""
        dice = random.Random(802)
        for _ in range(60):
            names = [f"SW{n}" for n in range(1, dice.randint(2, 6) + 1)]
            ports: dict[str, list[str]] = {name: [] for name in names}
            cables = []
            for _cable in range(dice.randint(1, 10)):
                ends = []
                for name in dice.sample(names, 2):
                    ports[name].append(f"Gi0/{len(ports[name]) + 1}")
                    ends.append(f"{name}:{ports[name][-1]}")
                cables.append((ends[0], ends[1]))
            state = _lab({n: p or ["Gi0/1"] for n, p in ports.items()}, [], cables)
            for name in names:
                _configure(state, name, f"spanning-tree vlan 1 priority {dice.randrange(4) * 4096}")
                for port in ports[name]:
                    _configure(state, name, f"int {port}",
                               f"spanning-tree cost {dice.randint(1, 9)}")
            forwards = {
                f"{name}:{port}": role in ("Root", "Desg")
                for name in names if ports[name]
                for port, role in _roles(state, name, 1).items()
            }
            group = {name: name for name in names}
            physical = {name: name for name in names}
            for one, other in cables:
                a, b = one.split(":")[0], other.split(":")[0]
                assert forwards[one] or forwards[other], "one end always forwards"
                if forwards[one] and forwards[other]:
                    assert group[a] != group[b], "a ring"
                    group = {n: group[a] if g == group[b] else g for n, g in group.items()}
                physical = {n: physical[a] if g == physical[b] else g for n, g in physical.items()}
            assert len(set(group.values())) == len(set(physical.values())), "cut off"


class TestRootMacro:
    def test_primary_and_secondary(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW3", "spanning-tree vlan 1,10 root primary")
        _configure(triangle, "SW2", "spanning-tree vlan 10 root secondary")
        assert _root(triangle, "SW1", 1) == _root(triangle, "SW1", 10) == "SW3"
        config = _show(triangle, "SW3", "show running-config")
        assert "\nspanning-tree vlan 1,10 priority 24576\n" in config
        _configure(triangle, "SW3", "no spanning-tree vlan 10 root primary")
        assert _root(triangle, "SW1", 10) == "SW2"

    @pytest.mark.parametrize(
        ("rival", "priority"), [(32768, 24576), (24576, 20480), (20480, 16384), (8192, 4096)]
    )
    def test_primary_goes_below_the_others(
        self, triangle: NetworkState, rival: int, priority: int
    ) -> None:
        _configure(triangle, "SW1", f"spanning-tree vlan 10 priority {rival}")
        _configure(triangle, "SW2", "spanning-tree vlan 10 root primary")
        assert triangle.device("SW2").stp_priorities == {10: priority}  # type: ignore[attr-defined]
        assert _root(triangle, "SW3") == "SW2"

    def test_primary_can_fail_and_changes_nothing(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW1", "spanning-tree vlan 10 priority 4096")
        before = triangle.model_dump_json()
        output = _configure(triangle, "SW2").execute("spanning-tree vlan 1,10 root primary")
        assert output.startswith("% Failed to make the bridge root for VLAN0010")
        assert triangle.model_dump_json() == before


class TestPortFastAndGuard:
    def test_edge_ports(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW2", "spanning-tree portfast default")
        rows = _show(triangle, "SW2", "show spanning-tree vlan 10").splitlines()[-3:]
        assert [row.endswith("P2p Edge") for row in rows] == [False, False, True]
        _configure(triangle, "SW2", "int gi0/3", "spanning-tree portfast disable")
        assert "Edge" not in _show(triangle, "SW2", "show spanning-tree")

    def test_guard_leaves_a_pc_alone(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW2", "int gi0/3", "spanning-tree portfast",
                   "spanning-tree bpduguard enable")
        assert why_unreachable(triangle, "PC-A", "PC-B") is None

    def test_guard_takes_a_port_to_a_switch_down(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW1", "int gi0/1", "shutdown")
        _configure(triangle, "SW2", "int gi0/2", "spanning-tree bpduguard enable")
        assert _show(triangle, "SW2", "show interfaces gi0/2").splitlines()[0] == (
            "GigabitEthernet0/2 is down, line protocol is down (err-disabled)"
        )
        assert "(notconnect)" in _show(triangle, "SW3", "show interfaces gi0/2")
        assert why_unreachable(triangle, "PC-A", "PC-B") == (
            "BPDU guard took SW2 Gi0/2 down: there is a switch behind it"
        )
        _configure(triangle, "SW2", "int gi0/2", "no spanning-tree bpduguard")
        assert why_unreachable(triangle, "PC-A", "PC-B") is None

    def test_the_default_guards_only_portfast_ports(self) -> None:
        state = _lab({"SW1": ["Gi0/1"], "SW2": ["Gi0/1"]}, [], [("SW1:Gi0/1", "SW2:Gi0/1")])
        _configure(state, "SW1", "spanning-tree portfast bpduguard default")
        assert state.interface_is_up("SW1", "Gi0/1")
        _configure(state, "SW1", "int gi0/1", "spanning-tree portfast edge")
        assert not state.interface_is_up("SW1", "Gi0/1")
        _configure(state, "SW1", "int gi0/1", "switchport mode trunk")  # a trunk ignores PortFast
        assert state.interface_is_up("SW1", "Gi0/1")


class TestCommands:
    def test_output(self, triangle: NetworkState) -> None:
        _configure(triangle, "SW3", "spanning-tree mode rapid-pvst")
        assert _show(triangle, "SW3", "sh sp vl 10") == "\n".join([
            "VLAN0010",
            "  Spanning tree enabled protocol rstp",
            "  Root ID    Priority    32778",
            "             Address     0200.0000.0001",
            "             Cost        4",
            "             Port        1 (GigabitEthernet0/1)",
            "",
            "  Bridge ID  Priority    32778  (priority 32768 sys-id-ext 10)",
            "             Address     0200.0000.0003",
            "",
            "Interface           Role Sts Cost      Prio.Nbr Type",
            "------------------- ---- --- --------- -------- --------------------------------",
            "Gi0/1               Root FWD 4         128.1    P2p",
            "Gi0/2               Altn BLK 4         128.2    P2p",
            "Gi0/3               Desg FWD 4         128.3    P2p",
        ])
        assert "This bridge is the root" in _show(triangle, "SW1", "show spanning-tree vlan 10")
        assert re.findall("VLAN....", _show(triangle, "SW1", "show spanning-tree")) == [
            "VLAN0001", "VLAN0010",
        ]

    def test_nothing_to_show(self) -> None:
        state = _lab({"SW1": ["Gi0/1"]}, [], [])
        assert _show(state, "SW1", "show spanning-tree") == "No spanning tree instance exists."
        assert _show(state, "SW1", "show spanning-tree vlan 9") == (
            "Spanning tree instance(s) for vlan 9 does not exist."
        )

    def test_blocked_vlans_leave_the_trunk_list(self, triangle: NetworkState) -> None:
        switch = triangle.device("SW3")
        assert blocked_vlans(triangle, switch, switch.get_interface("Gi0/2")) == {1, 10}  # type: ignore[arg-type]
        _configure(triangle, "SW2", "spanning-tree vlan 10 priority 0")
        allowed, forwarding = _show(triangle, "SW3", "show interfaces trunk").split("\n\n")[1:]
        assert allowed.splitlines()[2:] == ["Gi0/1       1,10", "Gi0/2       1,10"]
        assert forwarding.splitlines()[2:] == ["Gi0/1       1", "Gi0/2       10"]

    def test_running_config_can_be_pasted_back(self, triangle: NetworkState) -> None:
        _configure(
            triangle, "SW2", "spanning-tree mode rapid-pvst", "spanning-tree portfast default",
            "spanning-tree portfast bpduguard default", "spanning-tree vlan 1,10-12 priority 8192",
            "spanning-tree vlan 20 priority 0", "int gi0/3", "spanning-tree portfast disable",
            "spanning-tree bpduguard disable", "spanning-tree cost 7",
            "spanning-tree vlan 10,20 cost 9",
        )
        config = _show(triangle, "SW2", "show running-config")
        assert "spanning-tree vlan 1,10-12 priority 8192\n" in config
        assert "spanning-tree vlan 20 priority 0\n" in config
        fresh = _lab({"SW2": ["Gi0/1", "Gi0/2", "Gi0/3"]}, [], [])
        lines = [line for line in config.splitlines()[4:] if line != "!end"]
        _configure(fresh, "SW2", *lines)
        assert _show(fresh, "SW2", "show running-config") == config

    def test_no_restores_the_defaults(self, triangle: NetworkState) -> None:
        before = triangle.model_dump_json()
        pairs = [
            ("spanning-tree mode rapid-pvst", "no spanning-tree mode"),
            ("spanning-tree vlan 10 priority 0", "no spanning-tree vlan 10 priority"),
            ("spanning-tree portfast default", "no spanning-tree portfast default"),
            ("spanning-tree portfast bpduguard default",
             "no spanning-tree portfast bpduguard default"),
        ]
        ports = [
            ("spanning-tree cost 9", "no spanning-tree cost"),
            ("spanning-tree vlan 10 cost 9", "no spanning-tree vlan 10 cost"),
            ("spanning-tree portfast", "no spanning-tree portfast"),
            ("spanning-tree bpduguard enable", "no spanning-tree bpduguard enable"),
        ]
        for start, commands in (([], pairs), (["int gi0/3"], ports)):
            for on, off in commands:
                _configure(triangle, "SW2", *start, on)
                assert triangle.model_dump_json() != before, on
                _configure(triangle, "SW2", *start, off)
                assert triangle.model_dump_json() == before, off

    @pytest.mark.parametrize(
        ("command", "caret"),
        [
            ("spanning-tree vlan 10 priority 5", 31),
            ("spanning-tree vlan 10 priority 65536", 31),
            ("spanning-tree vlan 5000 priority 0", 19),
            ("spanning-tree vlan 10 root first", 27),
            ("spanning-tree vlan 10 cost 4", 22),  # on an interface only
            ("spanning-tree mode mst", 19),
        ],
    )
    def test_mistakes(self, triangle: NetworkState, command: str, caret: int) -> None:
        assert _configure(triangle, "SW2").execute(command) == f"{INVALID}\n{' ' * caret}^"

    def test_not_on_a_vlan_interface(self, triangle: NetworkState) -> None:
        session = _configure(triangle, "SW2", "int vlan 10")
        assert session.execute("spanning-tree cost 4").startswith("% Invalid input")

    def test_only_on_switches(self, triangle: NetworkState) -> None:
        assert _show(triangle, "PC-A", "show spanning-tree").startswith(INVALID)
