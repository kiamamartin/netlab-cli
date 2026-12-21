"""Dynamic ARP inspection: commands, which ARP gets through, and show."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.reachability import why_unreachable
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "security" / "ccna-dai-001.yaml"
)
INSPECT = "ip arp inspection vlan 10"
TRUST = "ip arp inspection trust"
SW1 = [INSPECT, "int range g0/1 - 2", TRUST]
SW2 = [INSPECT, "int g0/1", TRUST]


@pytest.fixture()
def lab() -> NetworkState:
    return build_initial_state(LAB)


def _run(state: NetworkState, device: str, *commands: str) -> list[str]:
    session = CliSession(state, device)
    return [session.execute(command) for command in ("enable", "conf t", *commands)][2:]


def _configure(state: NetworkState, device: str, *commands: str) -> None:
    outputs = _run(state, device, *commands)
    assert outputs == [""] * len(commands), outputs


def _why(state: NetworkState) -> str | None:
    return why_unreachable(state, "PC-A", "SRV1")


class TestWhatGetsThrough:
    def test_the_impostor_breaks_the_gateway(self, lab: NetworkState) -> None:
        assert _why(lab) == "more than one device has the address 192.168.10.1"

    def test_inspection_drops_the_impostor(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2)
        assert _why(lab) is None

    def test_an_untrusted_uplink_drops_the_real_gateway_too(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", INSPECT)
        why = _why(lab)
        assert why is not None
        assert "drops the ARP of HACKER on Gi0/3" in why
        assert "drops the ARP of R1 on Gi0/1" in why

    def test_a_switch_has_no_binding_for_clients_of_another(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2)
        _configure(lab, "SW1", INSPECT, "int g0/1", TRUST)
        assert _why(lab) == (
            "dynamic ARP inspection on SW1 drops the ARP of PC-A on Gi0/2: no DHCP snooping "
            "binding for it on that port (ip arp inspection trust on the way to routers and "
            "switches)"
        )
        _configure(lab, "SW1", "int g0/2", TRUST)
        assert _why(lab) is None

    def test_without_snooping_there_are_no_bindings(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2, "exit", "no ip dhcp snooping")
        why = _why(lab)
        assert why is not None and "drops the ARP of PC-A on Gi0/2: DHCP snooping is off" in why

    def test_a_trusted_port_channel_trusts_its_ports(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", INSPECT, "int g0/1", "channel-group 1 mode on", "int po1", TRUST)
        _configure(lab, "SW1", "int g0/2", "channel-group 1 mode on")
        assert _why(lab) is None

    def test_other_vlans_are_not_inspected(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", "ip arp inspection vlan 20")
        assert _why(lab) == "more than one device has the address 192.168.10.1"


class TestCommands:
    @pytest.mark.parametrize(
        "command",
        ["ip arp inspection", "ip arp inspection vlan", "ip arp inspection vlan 0",
         "ip arp inspection validate", "ip arp inspection validate ip ip",
         "ip arp inspection x"],
    )
    def test_global_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "SW2", command)[0].startswith("%")
        assert not lab.device("SW2").arp_inspection_vlans  # type: ignore[attr-defined]

    @pytest.mark.parametrize(
        "command",
        ["ip arp inspection", "ip arp inspection limit", "ip arp inspection limit rate 5000"],
    )
    def test_port_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "SW2", "int g0/2", command)[1].startswith("%")

    def test_not_on_a_vlan_interface_or_a_router(self, lab: NetworkState) -> None:
        assert _run(lab, "SW2", "int vlan 10", TRUST)[1].startswith("%")
        assert _run(lab, "R1", INSPECT)[0].startswith("% Invalid input")

    def test_running_config_and_show(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2, "int g0/2", "ip arp inspection limit rate 20", "exit",
                   "ip arp inspection validate ip src-mac")
        config = CliSession(lab, "SW2").execute("show running-config").splitlines()
        assert "ip arp inspection vlan 10" in config
        assert "ip arp inspection validate src-mac ip" in config
        assert " ip arp inspection trust" in config
        assert " ip arp inspection limit rate 20" in config
        shown = CliSession(lab, "SW2").execute("show ip arp inspection").splitlines()
        assert shown[0] == "Source Mac Validation      : Enabled"
        assert shown[-1].split() == ["10", "Enabled", "Active"]
        ports = CliSession(lab, "SW2").execute("show ip arp inspection interfaces").splitlines()
        assert [row.split() for row in ports[2:]] == [
            ["Gi0/1", "Trusted", "None"], ["Gi0/2", "Untrusted", "20"],
            ["Gi0/3", "Untrusted", "15"],
        ]
        _configure(lab, "SW2", "no ip arp inspection vlan 10", "no ip arp inspection validate",
                   "int g0/1", "no ip arp inspection trust", "int g0/2",
                   "no ip arp inspection limit rate")
        config = CliSession(lab, "SW2").execute("show running-config")
        assert "arp inspection" not in config

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(lab, "SW2", *SW2, "exit", "ip arp inspection validate dst-mac")
        save_session("lab", "SW2", lab, 1)
        restored = load_session("lab")[1]
        assert CliSession(restored, "SW2").execute("show running-config") == (
            CliSession(lab, "SW2").execute("show running-config")
        )
        assert _why(restored) is None
