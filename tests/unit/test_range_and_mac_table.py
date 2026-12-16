"""``interface range``, hardware addresses and ``show mac address-table``."""

from __future__ import annotations

import re

import pytest

from netlab.ios.machine import CliSession
from netlab.network.mac_table import mac_table
from netlab.network.state import NetworkState
from tests.unit.test_spanning_tree import INVALID, _configure, _lab, _show

PORTS = ["Gi0/1", "Gi0/2", "Gi0/3", "Gi0/4", "Gi0/5"]


@pytest.fixture()
def lab() -> NetworkState:
    """SW1 and SW2 joined twice, PC-A and PC-C on SW1, PC-B on SW2."""
    return _lab(
        {"SW1": PORTS, "SW2": PORTS[:3]},
        ["PC-A", "PC-B", "PC-C"],
        [("SW1:Gi0/1", "SW2:Gi0/1"), ("SW1:Gi0/2", "SW2:Gi0/2"),
         ("SW1:Gi0/3", "PC-A:Ethernet0"), ("SW1:Gi0/4", "PC-C:Ethernet0"),
         ("SW2:Gi0/3", "PC-B:Ethernet0")],
    )


def _table(state: NetworkState, device: str = "SW1", *options: str) -> list[str]:
    output = _show(state, device, " ".join(["show mac address-table", *options]))
    return output.splitlines()[5:]


class TestInterfaceRange:
    def test_every_port_gets_the_command(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1", "interface range gi0/3 - 4 , gi0/5")
        assert session.prompt() == "SW1(config-if-range)#"
        for command in ("switchport mode access", "switchport access vlan 10", "shutdown"):
            assert session.execute(command) == ""
        for name in ("Gi0/3", "Gi0/4", "Gi0/5"):
            port = lab.get_interface("SW1", name)
            assert (port.access_vlan, port.admin_enabled) == (10, False)
        assert lab.get_interface("SW1", "Gi0/2").access_vlan == 1
        configuration = session.execute("do show running-config")
        assert "interface GigabitEthernet0/5\n shutdown" in configuration
        assert session.execute("exit") == ""
        assert session.prompt() == "SW1(config)#"

    def test_written_in_other_ways(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1")
        for spelling in ("int r gi0/1-2", "interface range GigabitEthernet0/1 -2"):
            assert session.execute(spelling) == ""
            assert session.execute("switchport mode trunk") == ""
        assert session.execute("interface gi0/3") == ""  # from the range to one port
        assert session.prompt() == "SW1(config-if)#"

    def test_one_failure_changes_nothing(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1", "int range gi0/1 - 2", "channel-group 1 mode active")
        session = _configure(lab, "SW1", "int range gi0/2 - 3")
        assert "does not go with" in session.execute("channel-group 1 mode desirable")
        assert lab.get_interface("SW1", "Gi0/3").channel_group is None
        assert lab.get_interface("SW1", "Gi0/2").channel_mode == "active"

    @pytest.mark.parametrize(
        "spelling",
        ["int range gi0/4-2", "int range gi0/1-9", "int range xx0/1-2",
         "int range gi0/1-2, gi0/2", "int range", "int range gi0/1 - "],
    )
    def test_mistakes(self, lab: NetworkState, spelling: str) -> None:
        session = _configure(lab, "SW1")
        assert session.execute(spelling).startswith("% I")
        assert session.prompt() == "SW1(config)#"


class TestMacTable:
    def test_hardware_addresses_stay_the_same(self, lab: NetworkState) -> None:
        address = lab.device("PC-A").mac_address("Ethernet0")
        assert re.fullmatch(r"02[0-9a-f]{2}\.[0-9a-f]{4}\.[0-9a-f]{4}", address)
        assert address == "0256.7441.fc1f"  # from the name, so every session agrees
        assert address != lab.device("PC-C").mac_address("Ethernet0")
        assert f"Physical Address .......: {address}" in _show(lab, "PC-A", "ipconfig")
        assert f"Hardware address is {address}" in _show(lab, "PC-A", "show interfaces")

    def test_each_host_on_the_port_it_is_behind(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int range gi0/1 - 2", "switchport mode trunk")
        _configure(lab, "SW2", "int range gi0/1 - 2", "switchport mode trunk")
        _configure(lab, "SW1", "int range gi0/3-4", "switchport access vlan 10")
        pc = {name: lab.device(name).mac_address("Ethernet0") for name in ("PC-A", "PC-B", "PC-C")}
        assert _table(lab) == [
            f"   1    {pc['PC-B']}    DYNAMIC     Gi0/1",
            f"  10    {pc['PC-C']}    DYNAMIC     Gi0/4",
            f"  10    {pc['PC-A']}    DYNAMIC     Gi0/3",
            "Total Mac Addresses for this criterion: 3",
        ]  # not also on Gi0/2: SW2 blocks its end of that cable
        assert _table(lab, "SW1", "vlan", "10")[-1].endswith(": 2")
        assert _table(lab, "SW1", "dynamic", "interface", "gi0/3")[0].endswith("Gi0/3")
        assert _table(lab, "SW2")[0].endswith("Gi0/3")

    def test_a_bundle_is_one_port(self, lab: NetworkState) -> None:
        for switch in ("SW1", "SW2"):
            _configure(lab, switch, "int range gi0/1 - 2", "channel-group 1 mode on")
        assert {entry.port for entry in mac_table(lab, lab.device("SW1"))} >= {"Po1"}  # type: ignore[arg-type]

    def test_nothing_on_a_dead_port(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int gi0/3", "shutdown")
        assert "Gi0/3" not in "\n".join(_table(lab))

    @pytest.mark.parametrize(
        "options", ["vlan", "vlan 0", "interface", "interface gi0/9", "dynamic bogus"],
    )
    def test_mistakes(self, lab: NetworkState, options: str) -> None:
        assert _show(lab, "SW1", f"show mac address-table {options}").startswith("%")

    def test_only_on_switches(self) -> None:
        state = _lab({"SW1": ["Gi0/1"]}, ["PC-A"], [("SW1:Gi0/1", "PC-A:Ethernet0")])
        assert CliSession(state, "PC-A").execute("show mac address-table").startswith(INVALID)
