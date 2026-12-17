"""Port security: what it allows, refuses and shuts down, and the commands."""

from __future__ import annotations

import pytest

from netlab.ios.machine import CliSession
from netlab.network.ping_path import ping_path
from netlab.network.reachability import why_unreachable
from netlab.network.state import NetworkState
from tests.unit.test_spanning_tree import INVALID, _configure, _lab, _show

SECURE = "switchport port-security"
ON = ["switchport mode access", SECURE]


@pytest.fixture()
def lab() -> NetworkState:
    """PC-A on SW1; PC-B and PC-C on SW2, which is plugged into SW1 Gi0/2."""
    state = _lab(
        {"SW1": ["Gi0/1", "Gi0/2", "Gi0/3"], "SW2": ["Gi0/1", "Gi0/2", "Gi0/3"]},
        ["PC-A", "PC-B", "PC-C"],
        [("SW1:Gi0/1", "PC-A:Ethernet0"), ("SW1:Gi0/2", "SW2:Gi0/1"),
         ("SW2:Gi0/2", "PC-B:Ethernet0"), ("SW2:Gi0/3", "PC-C:Ethernet0")],
    )
    for number, name in enumerate(("PC-A", "PC-B", "PC-C"), start=1):
        CliSession(state, name).execute(f"ip address 10.0.0.{number} 255.255.255.0")
    return state


def _address(state: NetworkState, host: str) -> str:
    return state.device(host).mac_address("Ethernet0")


class TestViolations:
    def test_one_host_per_port_is_fine(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int gi0/1", *ON)
        assert why_unreachable(lab, "PC-A", "PC-B") is None
        assert "Secure-up" in _show(lab, "SW1", "show port-security interface gi0/1")

    def test_shutdown_takes_the_port_down_for_everybody(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int gi0/2", *ON)
        assert not lab.interface_is_up("SW1", "Gi0/2")
        assert not lab.interface_is_up("SW2", "Gi0/1")
        assert "port security took SW1 Gi0/2 down" in str(why_unreachable(lab, "PC-B", "PC-A"))
        assert "(err-disabled)" in _show(lab, "SW1", "show interfaces gi0/2")
        assert "Secure-shutdown" in _show(lab, "SW1", "show port-security interface gi0/2")
        _configure(lab, "SW2", "int gi0/3", "shutdown")  # the cause is gone
        assert why_unreachable(lab, "PC-B", "PC-A") is None

    @pytest.mark.parametrize(("mode", "counted"), [("restrict", "1"), ("protect", "0")])
    def test_only_the_stranger_is_kept_out(
        self, lab: NetworkState, mode: str, counted: str
    ) -> None:
        _configure(lab, "SW1", "int gi0/2", *ON, f"{SECURE} violation {mode}")
        assert why_unreachable(lab, "PC-B", "PC-A") is None
        refusal = f"port security on SW1 Gi0/2 does not allow {_address(lab, 'PC-C')}"
        assert refusal in str(why_unreachable(lab, "PC-C", "PC-A"))
        assert refusal in str(why_unreachable(lab, "PC-A", "PC-C"))  # no reply comes back
        assert why_unreachable(lab, "PC-C", "PC-B") is None  # SW1 is not on the way
        assert not ping_path(lab, "PC-C", "10.0.0.1").answered
        summary = _show(lab, "SW1", "show port-security").splitlines()[3].split()
        assert summary == ["Gi0/2", "1", "1", counted, mode.capitalize()]
        table = _show(lab, "SW1", "show mac address-table")
        assert f"{_address(lab, 'PC-B')}    STATIC      Gi0/2" in table
        assert _address(lab, "PC-C") not in table

    def test_a_higher_maximum(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int gi0/2", *ON, f"{SECURE} maximum 2")
        assert why_unreachable(lab, "PC-C", "PC-A") is None

    def test_a_configured_address_goes_first(self, lab: NetworkState) -> None:
        _configure(
            lab, "SW1", "int gi0/2", *ON, f"{SECURE} violation restrict",
            f"{SECURE} mac-address {_address(lab, 'PC-C')}",
        )
        assert why_unreachable(lab, "PC-C", "PC-A") is None
        assert why_unreachable(lab, "PC-B", "PC-A") is not None

    def test_the_address_of_a_switch_counts(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", "int range gi0/2 - 3", "shutdown")
        _configure(lab, "SW1", "int gi0/2", *ON, f"{SECURE} mac-address 0200.0000.0001")
        assert lab.interface_is_up("SW1", "Gi0/2")
        _configure(lab, "SW2", "int vlan 1", "ip address 10.0.0.9 255.255.255.0")
        assert not lab.interface_is_up("SW1", "Gi0/2")

    def test_nothing_happens_on_a_trunk(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int gi0/2", *ON, "switchport mode trunk")
        assert why_unreachable(lab, "PC-C", "PC-A") is None
        assert _show(lab, "SW1", "show port-security").count("Gi0/2") == 0

    def test_both_ends_of_a_cable(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "int gi0/2", *ON, f"{SECURE} maximum 2")
        _configure(lab, "SW2", "int gi0/1", *ON)
        assert why_unreachable(lab, "PC-B", "PC-A") is None


class TestCommands:
    def test_sticky_addresses_are_written_down(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1", "int gi0/1", *ON, f"{SECURE} mac-address sticky")
        line = f" {SECURE} mac-address sticky {_address(lab, 'PC-A')}"
        assert line in session.execute("do show running-config")
        listed = _show(lab, "SW1", "show port-security address")
        assert f"{_address(lab, 'PC-A')}    SecureSticky        Gi0/1" in listed

    def test_the_configuration_can_be_typed_in_again(self, lab: NetworkState) -> None:
        session = _configure(
            lab, "SW1", "int gi0/2", *ON, f"{SECURE} maximum 3",
            f"{SECURE} violation protect", f"{SECURE} mac-address sticky",
            f"{SECURE} mac-address 0200.0000.0001",
        )
        before = session.execute("do show running-config")
        lines = [line.strip() for line in before.splitlines() if "switchport" in line]
        assert len(lines) == 8
        _configure(
            lab, "SW1", "int gi0/2", f"no {SECURE}", f"no {SECURE} mac-address sticky",
            f"no {SECURE} mac-address 0200.0000.0001", f"no {SECURE} violation",
            f"no {SECURE} maximum", "no switchport mode",
        )
        assert SECURE not in session.execute("do show running-config")
        _configure(lab, "SW1", "int gi0/2", *lines)
        assert session.execute("do show running-config") == before

    @pytest.mark.parametrize(
        "spelling", ["0256.7441.FC1F", "02:56:74:41:fc:1f", "02-56-74-41-fc-1f"]
    )
    def test_spellings_of_an_address(self, lab: NetworkState, spelling: str) -> None:
        _configure(lab, "SW1", "int gi0/1", f"{SECURE} mac-address {spelling}")
        port = lab.get_interface("SW1", "Gi0/1")
        assert port.secure_addresses == {"0256.7441.fc1f": "static"}

    def test_needs_an_access_port(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1", "int gi0/1")
        assert "is a dynamic port" in session.execute(SECURE)
        session.execute("switchport mode trunk")
        assert "is a trunk port" in session.execute(SECURE)
        assert not lab.get_interface("SW1", "Gi0/1").port_security

    def test_not_together_with_a_channel_group(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1", "int gi0/1", *ON)
        assert "port security" in session.execute("channel-group 1 mode on")
        session = _configure(
            lab, "SW1", "int gi0/3", "switchport mode access", "channel-group 1 mode on"
        )
        assert "is in a channel group" in session.execute(SECURE)

    def test_no_more_addresses_than_the_maximum(self, lab: NetworkState) -> None:
        session = _configure(lab, "SW1", "int gi0/1", f"{SECURE} mac-address 0200.0000.0001")
        assert "the maximum" in session.execute(f"{SECURE} mac-address 0200.0000.0002")
        assert session.execute(f"{SECURE} maximum 2") == ""
        assert session.execute(f"{SECURE} mac-address 0200.0000.0002") == ""
        assert "more than 1" in session.execute(f"{SECURE} maximum 1")
        assert "more than 1" in session.execute(f"no {SECURE} maximum")

    @pytest.mark.parametrize(
        "options",
        ["maximum", "maximum 0", "violation", "violation stop", "mac-address",
         "mac-address 12", "mac-address 0100.0000.0001", "mac-address 02zz.0000.0001",
         "mac-address sticky 12", "bogus", "maximum 2 3"],
    )
    def test_mistakes(self, lab: NetworkState, options: str) -> None:
        session = _configure(lab, "SW1", "int gi0/1")
        assert session.execute(f"{SECURE} {options}").startswith("% I")

    @pytest.mark.parametrize("options", ["bogus", "interface", "interface gi0/9", "address 1"])
    def test_mistakes_in_show(self, lab: NetworkState, options: str) -> None:
        assert _show(lab, "SW1", f"show port-security {options}").startswith("%")

    def test_only_on_switches(self, lab: NetworkState) -> None:
        assert _show(lab, "PC-A", "show port-security").startswith(INVALID)
