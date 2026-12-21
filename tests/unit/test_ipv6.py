"""IPv6: addresses, link-local and EUI-64, SLAAC, static routes, ping and show."""

from __future__ import annotations

from ipaddress import IPv6Address, IPv6Network
from pathlib import Path

import pytest

from netlab.devices.ipv6 import eui64
from netlab.ios.machine import CliSession
from netlab.network import ipv6
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "routing" / "ccna-ipv6-001.yaml"
)
R1 = [
    "ipv6 unicast-routing", "int g0/0/0", "ipv6 address 2001:db8:acad:10::1/64",
    "ipv6 address fe80::1 link-local", "int g0/0/1", "ipv6 address 2001:db8:acad:12::1/64",
    "ipv6 address fe80::1 link-local", "exit", "ipv6 route ::/0 2001:db8:acad:12::2",
]
R2 = [
    "ipv6 unicast-routing", "int g0/0/0", "ipv6 address 2001:db8:acad:20::1/64",
    "ipv6 address fe80::2 link-local", "int g0/0/1", "ipv6 address 2001:db8:acad:12::2/64",
    "ipv6 address fe80::2 link-local", "exit",
    "ipv6 route 2001:db8:acad:10::/64 g0/0/1 fe80::1",
]
SRV1 = IPv6Address("2001:db8:acad:20::100")


@pytest.fixture()
def lab() -> NetworkState:
    return build_initial_state(LAB)


def _run(state: NetworkState, device: str, *commands: str) -> list[str]:
    session = CliSession(state, device)
    return [session.execute(command) for command in ("enable", "conf t", *commands)][2:]


def _configure(state: NetworkState, device: str, *commands: str) -> None:
    outputs = _run(state, device, *commands)
    assert outputs == [""] * len(commands), outputs


def _show(state: NetworkState, device: str, command: str) -> str:
    return CliSession(state, device).execute(command)


def test_eui64_is_the_textbook_one() -> None:
    # 00:1A:2B:3C:4D:5E: the seventh bit flips, and FFFE goes in the middle.
    assert eui64(IPv6Network("fe80::/64"), "001a.2b3c.4d5e") == IPv6Address(
        "fe80::21a:2bff:fe3c:4d5e"
    )


class TestCommands:
    @pytest.mark.parametrize(
        "command",
        [
            "ipv6 address 2001:db8::1",  # no prefix length
            "ipv6 address 2001:db8::1 link-local",  # not FE80
            "ipv6 address fe80::1/64",  # link-local as a global address
            "ipv6 address 2001:db8:1::/80 eui-64",
        ],
    )
    def test_bad_addresses(self, lab: NetworkState, command: str) -> None:
        output = _run(lab, "R1", "int g0/0/0", command)[1]
        assert output.startswith("%"), output
        assert lab.device("R1").get_interface("GigabitEthernet0/0/0").ipv6_addresses == []

    def test_overlapping_networks_are_refused(self, lab: NetworkState) -> None:
        out = _run(lab, "R1", "int g0/0/0", "ipv6 address 2001:db8:1::1/64", "int g0/0/1",
                   "ipv6 address 2001:db8:1::2/64")
        assert out[3] == "% 2001:DB8:1::/64 overlaps with GigabitEthernet0/0/0"

    def test_link_local_next_hop_needs_the_interface(self, lab: NetworkState) -> None:
        assert _run(lab, "R1", "ipv6 route ::/0 fe80::2")[0].startswith("% Invalid input")
        assert _run(lab, "R1", "ipv6 route ::/0 gi 0/0/1 fe80::2")[0] == ""

    def test_eui64_and_removal(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "int g0/0/0", "ipv6 address 2001:db8:acad:10::/64 eui-64")
        router = lab.device("R1")
        interface = router.get_interface("GigabitEthernet0/0/0")
        mac = router.mac_address(interface.name)
        made = eui64(IPv6Network("2001:db8:acad:10::/64"), mac)
        assert ipv6.global_addresses(lab, router, interface)[0].ip == made
        config = _show(lab, "R1", "show running-config")
        assert " ipv6 address 2001:DB8:ACAD:10::/64 eui-64" in config
        _configure(lab, "R1", "int g0/0/0", "no ipv6 address 2001:db8:acad:10::/64 eui-64")
        assert interface.ipv6_addresses == []

    def test_ipv6_enable_gives_only_a_link_local_address(self, lab: NetworkState) -> None:
        brief = _show(lab, "R1", "show ipv6 interface brief")
        assert brief.splitlines()[:2] == ["GigabitEthernet0/0/0   [up/up]", "    unassigned"]
        _configure(lab, "R1", "int g0/0/0", "ipv6 enable")
        local = _show(lab, "R1", "show ipv6 interface brief").splitlines()[1].strip()
        assert local.startswith("FE80::") and "FFFE" not in local and "FF:FE" in local

    def test_ping_forms(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", *R2)
        assert "!!!!!" in _show(lab, "PC-A", "ping ipv6 2001:db8:acad:20::100")
        assert "!!!!!" in _show(lab, "PC-A", "ping 2001:DB8:ACAD:20::100")
        assert _show(lab, "PC-A", "ping fe80::1").startswith("% A link-local address needs")
        assert _show(lab, "PC-A", "ping 2001:db8::zz").startswith("% Invalid input")

    def test_ipv4_only_hosts_look_as_before(self, lab: NetworkState) -> None:
        state = build_initial_state(LAB)
        host = state.device("PC-A").get_interface("Ethernet0")
        host.ipv6_addresses, host.ipv6_autoconfig = [], False
        state.device("PC-A").ipv6_gateway = None
        assert "IPv6" not in _show(state, "PC-A", "ipconfig")

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(lab, "R1", *R1)
        save_session("lab", "R1", lab, 1)
        restored = load_session("lab")[1]
        assert _show(restored, "R1", "show running-config") == _show(
            lab, "R1", "show running-config"
        )


class TestForwarding:
    def test_routers_pass_on_only_with_unicast_routing(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", *R2, "no ipv6 unicast-routing")
        why = ipv6.why_unreachable(lab, "PC-A", SRV1)
        assert why == "R2 does not pass IPv6 packets on: ipv6 unicast-routing is off"
        assert "!!!!!" in _show(lab, "R2", "ping 2001:db8:acad:20::100")  # its own traffic

    def test_slaac_needs_advertisements(self, lab: NetworkState) -> None:
        pc_b = lab.device("PC-B")
        port = pc_b.get_interface("Ethernet0")
        assert ipv6.global_addresses(lab, pc_b, port) == []
        _configure(lab, "R2", "int g0/0/0", "ipv6 address 2001:db8:acad:20::1/64")
        assert ipv6.global_addresses(lab, pc_b, port) == []  # no ipv6 unicast-routing
        _configure(lab, "R2", "ipv6 unicast-routing")
        (learned,) = ipv6.global_addresses(lab, pc_b, port)
        assert learned.network == IPv6Network("2001:db8:acad:20::/64")
        assert ipv6.gateway(lab, pc_b) == (port, ipv6.link_local(lab.device("R2"),
                                           lab.device("R2").get_interface("Gi0/0/0")))

    def test_wrong_gateway_is_named(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1[:-1])  # no default route
        _configure(lab, "R2", *R2)
        assert ipv6.why_unreachable(lab, "PC-A", SRV1) == (
            "R1 has no IPv6 route to 2001:DB8:ACAD:20::100"
        )
        _configure(lab, "R1", "ipv6 route ::/0 2001:db8:acad:12::2", "int g0/0/0",
                   "no ipv6 address fe80::1 link-local")
        assert ipv6.why_unreachable(lab, "PC-A", SRV1) == (
            "no device on the link of PC-A Eth0 has FE80::1, the gateway"
        )

    def test_a_pulled_cable(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", *R2, "int g0/0/1", "shutdown")
        assert "!!!!!" not in _show(lab, "PC-A", "ping 2001:db8:acad:20::100")

    def test_show_ipv6_route(self, lab: NetworkState) -> None:
        _configure(lab, "R2", *R2)
        table = _show(lab, "R2", "show ipv6 route").splitlines()
        assert table[0] == "IPv6 Routing Table - default - 6 entries"
        assert table[2:4] == [
            "S   2001:DB8:ACAD:10::/64 [1/0]", "     via GigabitEthernet0/0/1, FE80::1",
        ]
        _configure(lab, "R2", "int g0/0/1", "shutdown")
        assert "2001:DB8:ACAD:10::/64" not in _show(lab, "R2", "show ipv6 route")
