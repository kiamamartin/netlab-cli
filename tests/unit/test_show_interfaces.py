"""``show interfaces``: rendered from state, showing only what is modelled."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file

SCENARIO = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"
SHOW = "do show interfaces"


def _session(hostname: str, *commands: str) -> CliSession:
    session = CliSession(build_initial_state(load_scenario_file(SCENARIO)), hostname)
    for command in ("enable", "configure terminal", *commands):
        assert session.execute(command) == ""
    return session


def test_lists_every_interface() -> None:
    output = _session("SW1").execute(SHOW)
    heads = [line for line in output.splitlines() if not line.startswith(" ")]
    assert heads == [
        f"GigabitEthernet0/{n} is up, line protocol is up (connected)" for n in (1, 2, 3)
    ]


@pytest.mark.parametrize("name", ["gi0/1", "gi 0/1", "GigabitEthernet0/1"])
def test_one_interface(name: str) -> None:
    session = _session("SW1")
    address = session.device.mac_address("Gi0/1")
    assert session.execute(f"{SHOW} {name}") == (
        "GigabitEthernet0/1 is up, line protocol is up (connected)\n"
        f"  Hardware address is {address}\n"
        "  Description: Uplink-to-R1"
    )


def test_shutdown_and_unconnected_switch_ports() -> None:
    session = _session("SW1", "interface gi0/2", "shutdown", "interface gi0/9")
    assert session.execute(f"{SHOW} gi0/2").splitlines()[0] == (
        "GigabitEthernet0/2 is administratively down, line protocol is down (disabled)"
    )
    assert session.execute(f"{SHOW} gi0/9").splitlines()[0] == (
        "GigabitEthernet0/9 is down, line protocol is down (notconnect)"
    )


def test_far_end_of_a_shut_port_is_down_not_disabled() -> None:
    """Only the port that was shut is *administratively* down."""
    session = _session("R1", "interface gi0/0/0", "shutdown")
    session.execute("connect SW1")
    assert session.execute("show interfaces gi0/1").splitlines()[0] == (
        "GigabitEthernet0/1 is down, line protocol is down (notconnect)"
    )
    brief = session.execute("show ip interface brief").splitlines()[2].split()
    assert brief == ["Gi0/1", "unassigned", "down", "down"]


def test_router_addressing_and_tag() -> None:
    session = _session(
        "R1", "interface gi0/0/0.10", "encapsulation dot1q 10",
        "ip address 192.168.10.1 255.255.255.0",
    )
    parent = session.device.mac_address("Gi0/0/0")
    assert session.execute(f"{SHOW} gi0/0/0.10") == (
        "GigabitEthernet0/0/0.10 is up, line protocol is up\n"
        f"  Hardware address is {parent}\n"
        "  Internet address is 192.168.10.1/24\n"
        "  Encapsulation 802.1Q Virtual LAN, Vlan ID 10"
    )


def test_state_matches_show_ip_interface_brief() -> None:
    """A subinterface goes down with its parent, in both commands."""
    session = _session("R1", "interface gi0/0/0.10", "interface gi0/0/0", "shutdown")
    assert "GigabitEthernet0/0/0.10 is down, line protocol is down" in session.execute(SHOW)
    brief = session.execute("do show ip interface brief").splitlines()[-1].split()
    assert brief == ["Gi0/0/0.10", "unassigned", "down", "down"]


def test_follows_a_renamed_device_and_works_on_hosts() -> None:
    assert "is up" in _session("SW1", "hostname CORE").execute(SHOW)
    assert "Ethernet0 is up" in _session("PC-A").execute(SHOW)


@pytest.mark.parametrize("command", ["show interfaces trunk", "sh int t", "sh in trunk"])
def test_trunk_form_is_unaffected(command: str) -> None:
    session = _session("SW1", "interface gi0/1", "switchport mode trunk")
    assert session.execute(f"do {command}").startswith("Port ")


def test_mistakes() -> None:
    session = _session("SW1", "end")
    assert session.execute("show interfaces bogus") == (
        "% Invalid input detected at '^' marker.\n                ^"
    )
    assert session.execute("show interfaces gi0/77") == (
        "% SW1: unknown interface GigabitEthernet0/77"
    )
    assert "GigabitEthernet0/77" not in session.device.interfaces
