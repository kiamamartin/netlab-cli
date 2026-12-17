"""The labs on spanning tree, switch management, subnetting and backup routes."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_scenario_loader import minimal_scenario_dict

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file, parse_scenario
from netlab.scenarios.loader import validate_requirements

ROOT = Path(__file__).parents[2] / "scenarios"
Part = tuple[str, list[str]]


def _grade(path: str, *parts: Part) -> Assessment:
    lab = load_scenario_file(ROOT / f"{path}.yaml")
    state = build_initial_state(lab)
    for device, commands in parts:
        session = CliSession(state, device)
        host = device.startswith(("PC", "SRV", "INET"))
        for command in ("enable", *([] if host else ["conf t"]), *commands):
            assert session.execute(command) == "", f"{device}: {command}"
    result = grade(lab, state)
    assert all(check.detail for check in result.failed_checks)
    return result


# --- Spanning tree ----------------------------------------------------------------

TRUNK = ["int gi0/2", "switchport mode trunk", "switchport trunk allowed vlan 10,20"]
RING: list[Part] = [("SW2", TRUNK), ("SW3", TRUNK)]
ROOTS: list[Part] = [
    ("SW2", ["spanning-tree vlan 10 root primary"]),
    ("SW3", ["spanning-tree vlan 20 priority 4096"]),
]
EDGE = ["spanning-tree portfast", "spanning-tree bpduguard enable"]
EDGES: list[Part] = [
    ("SW1", ["int gi0/3", *EDGE]),
    ("SW2", ["spanning-tree portfast default", "spanning-tree portfast bpduguard default"]),
    ("SW3", ["int gi0/3", *EDGE, "int gi0/4", *EDGE]),
]
SW1_ROOT: Part = ("SW1", ["spanning-tree vlan 10 priority 0"])


@pytest.mark.parametrize(
    ("parts", "points"),
    [
        ([], 0),
        (RING, 50),
        ([*RING, *ROOTS], 80),
        ([*RING, *ROOTS, *EDGES], 100),
        ([*RING, *ROOTS, *EDGES, SW1_ROOT], 85),
        ([("SW1", ["int gi0/3", EDGE[0]])], 2),  # half of 5, rounded down
        # Without the ring the roots are right, but nothing is redundant.
        (ROOTS, 30),
    ],
)
def test_spanning_tree(parts: list[Part], points: int) -> None:
    assert _grade("switching/ccna-stp-001", *parts).earned_points == points


# --- EtherChannel -----------------------------------------------------------------


def _channel(device: str, group: int, mode: str, *ports: str) -> Part:
    commands = [c for p in ports for c in (f"int {p}", f"channel-group {group} mode {mode}")]
    return device, [*commands, f"int port-channel {group}", "switchport mode trunk"]


LACP = [
    _channel("SW1", 1, "active", "gi0/1", "gi0/2"),
    _channel("SW2", 1, "passive", "gi0/1", "gi0/2"),
]
PAGP = [
    _channel("SW1", 2, "desirable", "gi0/3", "gi0/4"),
    _channel("SW3", 2, "auto", "gi0/1", "gi0/2"),
]


@pytest.mark.parametrize(
    ("parts", "points"),
    [
        ([], 0),
        ([*LACP, *PAGP], 100),
        (LACP, 50),
        ([*LACP, _channel("SW1", 2, "active", "gi0/3", "gi0/4"),
          _channel("SW3", 2, "active", "gi0/1", "gi0/2")], 84),  # the wrong protocol
        ([_channel("SW1", 1, "passive", "gi0/1", "gi0/2"), LACP[1]], 14),  # nobody asks
    ],
)
def test_etherchannel(parts: list[Part], points: int) -> None:
    assert _grade("switching/ccna-bundle-001", *parts).earned_points == points


# --- Port security ----------------------------------------------------------------

SECURE = "switchport port-security"
ACCESS = "switchport mode access"


def _address(host: str) -> str:
    lab = load_scenario_file(ROOT / "switching" / "ccna-portsec-001.yaml")
    return build_initial_state(lab).device(host).mac_address("Ethernet0")


DESKS = ["int range gi0/1 - 2", ACCESS, f"{SECURE} mac-address sticky", SECURE]
SERVER = ["int gi0/3", ACCESS, f"{SECURE} mac-address {_address('SRV1')}", SECURE]
ROOM = ["int gi0/4", ACCESS, f"{SECURE} violation restrict",
        f"{SECURE} mac-address {_address('PC-C')}", SECURE]


@pytest.mark.parametrize(
    ("commands", "points"),
    [
        ([], 0),
        ([*DESKS, *SERVER, *ROOM], 100),
        ([c for c in [*DESKS, *SERVER, *ROOM] if c != SECURE], 0),  # never turned on
        (["int range gi0/1 - 4", ACCESS, SECURE], 49),  # half of each, rounded down
        ([*ROOM, f"{SECURE} violation shutdown"], 15),
        ([*ROOM, f"{SECURE} maximum 2"], 15),  # lets the visitor in
        ([*SERVER, f"no {SECURE} mac-address {_address('SRV1')}",
          f"{SECURE} mac-address {_address('PC-A')}"], 10),  # cuts the server off
    ],
)
def test_port_security(commands: list[str], points: int) -> None:
    assert _grade("switching/ccna-portsec-001", ("SW1", commands)).earned_points == points


# --- Management -------------------------------------------------------------------


def _switch(number: int, allowed: str = "add 99") -> Part:
    return f"SW{number}", [
        "vlan 99", "name MGMT", "int vlan 99", f"ip address 10.0.99.1{number} 255.255.255.0",
        "no shutdown", "int gi0/1", f"switchport trunk allowed vlan {allowed}",
    ]


ADMIN: Part = ("SW1", ["int gi0/3", "switchport mode access", "switchport access vlan 99"])


@pytest.mark.parametrize(
    ("parts", "points"),
    [
        ([], 0),
        ([_switch(1), _switch(2), ADMIN], 100),
        ([_switch(1), _switch(2)], 70),  # the port of PC-ADMIN is forgotten
        ([_switch(1, "99"), _switch(2, "99"), ADMIN], 80),  # the staff are cut off
    ],
)
def test_management(parts: list[Part], points: int) -> None:
    assert _grade("switching/ccna-mgmt-001", *parts).earned_points == points


# --- Subnetting -------------------------------------------------------------------


def _router(*addresses: tuple[str, str, str]) -> list[str]:
    return [c for i, a, m in addresses for c in (f"int gi0/0/{i}", f"ip address {a} {m}")]


PLAN: list[Part] = [
    ("R1", _router(
        ("1", "172.20.8.1", "255.255.255.128"),
        ("2", "172.20.8.129", "255.255.255.192"),
        ("0", "172.20.8.209", "255.255.255.252"),
    )),
    ("R2", _router(
        ("1", "172.20.8.193", "255.255.255.240"), ("0", "172.20.8.210", "255.255.255.252"),
    )),
    ("PC-A", ["ip address 172.20.8.126 255.255.255.128", "ip default-gateway 172.20.8.1"]),
    ("PC-B", ["ip address 172.20.8.190 255.255.255.192", "ip default-gateway 172.20.8.129"]),
    ("SRV1", ["ip address 172.20.8.206 255.255.255.240", "ip default-gateway 172.20.8.193"]),
]


@pytest.mark.parametrize(("parts", "points"), [([], 0), (PLAN, 100), (PLAN[:2], 40)])
def test_subnetting(parts: list[Part], points: int) -> None:
    assert _grade("routing/ccna-subnet-001", *parts).earned_points == points


# --- Backup routes ----------------------------------------------------------------


def _routes(line: int, distance: str = "") -> list[Part]:
    return [
        ("R1", [f"ip route 0.0.0.0 0.0.0.0 10.0.{line}.2{distance}"]),
        ("R2", [f"ip route 192.168.10.0 255.255.255.0 10.0.{line}.1{distance}"]),
    ]


@pytest.mark.parametrize(
    ("parts", "points"),
    [
        ([], 0),
        (_routes(1), 40),
        ([*_routes(1), *_routes(2, " 10")], 100),
        ([*_routes(1), _routes(2, " 10")[0]], 60),  # the answers have no way back
        ([*_routes(1), *_routes(2)], 80),  # both lines in use at once
    ],
)
def test_backup_routes(parts: list[Part], points: int) -> None:
    assert _grade("routing/ccna-route-002", *parts).earned_points == points


def test_trying_a_cut_does_not_change_the_network() -> None:
    lab = load_scenario_file(ROOT / "routing" / "ccna-route-002.yaml")
    state = build_initial_state(lab)
    before = state.model_dump()
    grade(lab, state)
    assert state.model_dump() == before


# --- Author mistakes --------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"type": "stp_root", "device": "R1", "vlan_id": 10}, "needs a switch"),
        ({"type": "port_security", "device": "SW1", "interface": "Gi0/1", "host": "R1"},
         "host must be a PC or server"),
        ({"type": "stp_edge", "device": "SW1", "interface": "Gi0/9"}, "has no interface"),
        ({"type": "static_route", "device": "R1", "network": "10.0.0.0/8",
          "next_hop": "10.0.0.1", "without": "R1:Gi0/0"}, "there is no cable at 'R1:Gi0/0'"),
    ],
)
def test_author_mistakes(fields: dict, problem: str) -> None:
    data = minimal_scenario_dict()
    data["topology"]["devices"].append(
        {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]}
    )
    data["requirements"] = [{"id": "r", "category": "c", "points": 100, **fields}]
    assert problem in "; ".join(validate_requirements(parse_scenario(data)))
