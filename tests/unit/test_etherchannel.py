"""EtherChannel: which ports bundle, what they share, and what the rest sees."""

from __future__ import annotations

import pytest

from netlab.ios.machine import CliSession
from netlab.network.ping_path import ping_path
from netlab.network.reachability import why_unreachable
from netlab.network.state import NetworkState
from tests.unit.test_spanning_tree import INVALID, _configure, _lab, _roles, _show, _trunk


@pytest.fixture()
def pair() -> NetworkState:
    """PC-A - SW1 = SW2 - PC-B, with two trunks between the switches."""
    state = _lab(
        {"SW1": ["Gi0/1", "Gi0/2", "Gi0/3"], "SW2": ["Gi0/1", "Gi0/2", "Gi0/3"]},
        ["PC-A", "PC-B"],
        [("SW1:Gi0/1", "SW2:Gi0/1"), ("SW1:Gi0/2", "SW2:Gi0/2"),
         ("SW1:Gi0/3", "PC-A:Ethernet0"), ("SW2:Gi0/3", "PC-B:Ethernet0")],
    )
    for switch in ("SW1", "SW2"):
        _configure(state, switch, *_trunk("gi0/1", "gi0/2"))
    for number, host in enumerate(("PC-A", "PC-B"), start=1):
        CliSession(state, host).execute(f"ip address 10.0.0.{number} 255.255.255.0")
    return state


def _group(state: NetworkState, device: str, mode: str, *ports: str, group: int = 1) -> None:
    for port in ports or ("gi0/1", "gi0/2"):
        _configure(state, device, f"int {port}", f"channel-group {group} mode {mode}")


def _summary(state: NetworkState, device: str = "SW1") -> list[str]:
    return _show(state, device, "show etherchannel summary").splitlines()[9:]


@pytest.mark.parametrize(
    ("one", "other", "bundled"),
    [
        ("active", "active", True), ("active", "passive", True), ("passive", "passive", False),
        ("desirable", "auto", True), ("auto", "auto", False), ("desirable", "desirable", True),
        ("on", "on", True), ("on", "active", False), ("active", "desirable", False),
    ],
)
def test_modes(pair: NetworkState, one: str, other: str, bundled: bool) -> None:
    _group(pair, "SW1", one)
    _group(pair, "SW2", other)
    assert pair.topology.bundled_ports("SW1", 1) == (
        ["GigabitEthernet0/1", "GigabitEthernet0/2"] if bundled else []
    )
    assert pair.interface_is_up("SW1", "Port-channel1") is bundled
    assert why_unreachable(pair, "PC-A", "PC-B") is None  # if not bundled, as two links


def test_summary(pair: NetworkState) -> None:
    _group(pair, "SW1", "active")
    assert _summary(pair) == ["1      Po1(SD)        LACP        Gi0/1(I)  Gi0/2(I)"]
    _group(pair, "SW2", "passive", "gi0/1")
    assert _summary(pair) == ["1      Po1(SU)        LACP        Gi0/1(P)  Gi0/2(I)"]
    _configure(pair, "SW2", "int gi0/2", "channel-group 1 mode passive", "shutdown")
    assert _summary(pair) == ["1      Po1(SU)        LACP        Gi0/1(P)  Gi0/2(D)"]


def test_spanning_tree_sees_one_port(pair: NetworkState) -> None:
    _configure(pair, "SW2", "vlan 10")
    _configure(pair, "SW1", "vlan 10")
    assert _roles(pair, "SW2") == {"Gi0/1": "Root", "Gi0/2": "Altn"}
    for switch in ("SW1", "SW2"):
        _group(pair, switch, "active")
    assert _roles(pair, "SW2") == {"Po1": "Root"}
    tree = _show(pair, "SW2", "show spanning-tree vlan 10")
    assert "Port        65 (Port-channel1)" in tree
    assert "Cost        3\n" in tree
    _configure(pair, "SW2", "int po1", "spanning-tree cost 50")
    assert "Cost        50\n" in _show(pair, "SW2", "show spanning-tree vlan 10")
    trunks = _show(pair, "SW2", "show interfaces trunk")
    assert "Po1" in trunks and "Gi0/1" not in trunks


def test_a_bundle_breaks_a_tie_with_a_slower_way() -> None:
    """SW3 reaches SW1 by one cable, or by a bundle to SW2 and one more."""
    state = _lab(
        {"SW1": ["Gi0/1", "Gi0/2"], "SW2": ["Gi0/1", "Gi0/2", "Gi0/3"],
         "SW3": ["Gi0/1", "Gi0/2", "Gi0/3"]},
        [],
        [("SW1:Gi0/1", "SW2:Gi0/1"), ("SW1:Gi0/2", "SW3:Gi0/1"),
         ("SW2:Gi0/2", "SW3:Gi0/2"), ("SW2:Gi0/3", "SW3:Gi0/3")],
    )
    for switch in ("SW1", "SW2", "SW3"):
        ports = [n for n in state.device(switch).interface_names]
        _configure(state, switch, "vlan 10", *_trunk(*ports))
    for switch in ("SW2", "SW3"):
        _group(state, switch, "on", "gi0/2", "gi0/3")
    assert _roles(state, "SW3") == {"Gi0/1": "Root", "Po1": "Altn"}


def test_settings_reach_the_members(pair: NetworkState) -> None:
    for switch in ("SW1", "SW2"):
        _group(pair, switch, "active")
        _configure(pair, switch, "int port-channel 1", "switchport trunk allowed vlan 10")
    for port in ("Gi0/1", "Gi0/2", "Po1"):
        assert pair.get_interface("SW1", port).allowed_vlans == {10}
    assert pair.topology.bundled_ports("SW1", 1)
    _configure(pair, "SW1", "int po1", "shutdown")
    assert not pair.get_interface("SW1", "Gi0/2").admin_enabled
    assert not pair.interface_is_up("SW1", "Po1")


def test_a_member_that_differs_is_suspended(pair: NetworkState) -> None:
    for switch in ("SW1", "SW2"):
        _group(pair, switch, "active")
    _configure(pair, "SW1", "int gi0/2", "switchport trunk native vlan 99")
    assert _summary(pair) == ["1      Po1(SU)        LACP        Gi0/1(P)  Gi0/2(s)"]
    assert "(suspended)" in _show(pair, "SW1", "show interfaces gi0/2")
    assert why_unreachable(pair, "PC-A", "PC-B") is None
    _configure(pair, "SW1", "int gi0/1", "shutdown")
    reason = why_unreachable(pair, "PC-A", "PC-B")
    assert reason is not None and "SW1 Gi0/1 is shut down" in reason


def test_a_ping_survives_a_cable(pair: NetworkState) -> None:
    for switch in ("SW1", "SW2"):
        _group(pair, switch, "active")
    assert ping_path(pair, "PC-A", "10.0.0.2").request[1].port == "Gi0/1"
    _configure(pair, "SW1", "int gi0/1", "shutdown")
    path = ping_path(pair, "PC-A", "10.0.0.2")
    assert path.answered and path.request[1].port == "Gi0/2"


def test_cables_to_different_switches_do_not_bundle() -> None:
    state = _lab(
        {"SW1": ["Gi0/1", "Gi0/2"], "SW2": ["Gi0/1"], "SW3": ["Gi0/1"]},
        [], [("SW1:Gi0/1", "SW2:Gi0/1"), ("SW1:Gi0/2", "SW3:Gi0/1")],
    )
    _group(state, "SW1", "active")
    _group(state, "SW2", "active", "gi0/1")
    _group(state, "SW3", "active", "gi0/1")
    assert state.topology.bundled_ports("SW1", 1) == ["GigabitEthernet0/1"]
    assert state.topology.bundled_ports("SW3", 1) == []


def test_running_config_can_be_pasted_back(pair: NetworkState) -> None:
    for switch in ("SW1", "SW2"):
        _group(pair, switch, "active")
    _configure(pair, "SW1", "int gi0/2", "switchport trunk allowed vlan 5")  # suspended
    text = _configure(pair, "SW1").execute("do show running-config")
    assert " channel-group 1 mode active" in text
    copy = _lab({"SW1": ["Gi0/1", "Gi0/2", "Gi0/3"]}, [], [])
    session = _configure(copy, "SW1")
    for line in text[text.index("hostname"):].splitlines():
        assert session.execute(line) == "", line
    assert session.execute("do show running-config") == text


@pytest.mark.parametrize(
    "command",
    ["channel-group 1", "channel-group 0 mode on", "channel-group 49 mode on",
     "channel-group 1 mode maybe", "channel-group 1 mode on now"],
)
def test_mistakes(pair: NetworkState, command: str) -> None:
    assert _configure(pair, "SW1", "int gi0/1").execute(command).startswith("% In")


def test_where_it_is_not_allowed(pair: NetworkState) -> None:
    _group(pair, "SW1", "active", "gi0/1")
    session = _configure(pair, "SW1", "int gi0/2")
    assert "does not go with desirable" in session.execute("channel-group 1 mode desirable")
    assert pair.get_interface("SW1", "Gi0/2").channel_group is None
    session = _configure(pair, "SW1", "int po1")
    assert session.execute("channel-group 2 mode on").startswith(INVALID)
    assert session.execute("spanning-tree portfast").startswith(INVALID)
    assert "Invalid interface" in _configure(pair, "SW1").execute("int po99")


def test_leaving_a_group(pair: NetworkState) -> None:
    for switch in ("SW1", "SW2"):
        _group(pair, switch, "on")
    _configure(pair, "SW1", "int gi0/2", "no channel-group")
    assert pair.topology.bundled_ports("SW1", 1) == ["GigabitEthernet0/1"]
