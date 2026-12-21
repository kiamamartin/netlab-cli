"""DHCP snooping: commands, which offer a client takes, bindings and show."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.dhcp import answering_server, leased_from, why_no_address
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "security" / "ccna-snoop-001.yaml"
)
SW1 = ["ip dhcp snooping", "ip dhcp snooping vlan 10", "int g0/1", "ip dhcp snooping trust"]
SW2 = ["ip dhcp snooping", "ip dhcp snooping vlan 10", "int g0/1", "ip dhcp snooping trust"]


@pytest.fixture()
def lab() -> NetworkState:
    return build_initial_state(LAB)


def _run(state: NetworkState, device: str, *commands: str) -> list[str]:
    session = CliSession(state, device)
    return [session.execute(command) for command in ("enable", "conf t", *commands)][2:]


def _configure(state: NetworkState, device: str, *commands: str) -> None:
    outputs = _run(state, device, *commands)
    assert outputs == [""] * len(commands), outputs


def _answers(state: NetworkState) -> str:
    host = state.device("PC-A")
    found = answering_server(state, host, host.get_interface("Ethernet0"))  # type: ignore[arg-type]
    return found if isinstance(found, str) else found.node_id


class TestWhoAnswers:
    def test_the_nearest_server_answers_first(self, lab: NetworkState) -> None:
        assert leased_from(lab, lab.device("PC-A")).node_id == "ROGUE"  # type: ignore[arg-type,union-attr]
        assert _answers(lab) == "ROGUE"
        _configure(lab, "SW2", "int g0/3", "shutdown")
        assert _answers(lab) == "R1"

    def test_snooping_needs_the_vlan_too(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", "ip dhcp snooping")
        assert _answers(lab) == "ROGUE"
        _configure(lab, "SW2", "ip dhcp snooping vlan 20")
        assert _answers(lab) == "ROGUE"
        _configure(lab, "SW2", "ip dhcp snooping vlan 10")
        assert _answers(lab).startswith("DHCP snooping on SW2 drops the offer of ROGUE")

    def test_every_switch_on_the_way_must_trust(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2)
        assert _answers(lab) == "R1"
        _configure(lab, "SW1", *SW1[:2])  # snooping, but Gi0/1 to R1 untrusted
        # Every offer is dropped, so the reason names each: the rogue's and R1's.
        assert _answers(lab).endswith(
            "; DHCP snooping on SW1 drops the offer of R1: it comes in on Gi0/1, which is not "
            "trusted (ip dhcp snooping trust)"
        )
        _configure(lab, "SW1", *SW1[2:])
        assert _answers(lab) == "R1"

    def test_a_trusted_port_channel_trusts_its_ports(self, lab: NetworkState) -> None:
        state = lab
        _configure(state, "SW2", "ip dhcp snooping", "ip dhcp snooping vlan 10",
                   "int g0/1", "channel-group 1 mode on", "int po1", "ip dhcp snooping trust")
        _configure(state, "SW1", "int g0/2", "channel-group 1 mode on")
        assert _answers(state) == "R1"

    def test_clients_may_ask_from_untrusted_ports(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2)
        _configure(lab, "SW1", *SW1)
        output = CliSession(lab, "PC-A").execute("ip address dhcp")
        assert "192.168.10.11" in output and "192.168.10.1" in output
        host = lab.device("PC-A")
        assert why_no_address(lab, host, host.get_interface("Ethernet0")) is None  # type: ignore[arg-type]


class TestCommands:
    @pytest.mark.parametrize(
        "command", ["ip dhcp snooping vlan", "ip dhcp snooping vlan 5000", "ip dhcp snooping x"]
    )
    def test_global_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "SW2", command)[0].startswith("%")
        assert not lab.device("SW2").dhcp_snooping  # type: ignore[attr-defined]

    @pytest.mark.parametrize(
        "command",
        ["ip dhcp snooping", "ip dhcp snooping limit rate", "ip dhcp snooping limit rate 0"],
    )
    def test_port_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "SW2", "int g0/2", command)[1].startswith("%")

    def test_routers_have_no_snooping(self, lab: NetworkState) -> None:
        assert _run(lab, "R1", "ip dhcp snooping")[0].startswith("% Invalid input")

    def test_running_config_and_show(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2, "int g0/2", "ip dhcp snooping limit rate 15", "exit",
                   "no ip dhcp snooping information option")
        config = CliSession(lab, "SW2").execute("show running-config").splitlines()
        assert config[config.index("hostname SW2") + 1 :][:3] == [
            "ip dhcp snooping vlan 10", "no ip dhcp snooping information option",
            "ip dhcp snooping",
        ]
        assert " ip dhcp snooping trust" in config
        assert " ip dhcp snooping limit rate 15" in config
        shown = CliSession(lab, "SW2").execute("show ip dhcp snooping").splitlines()
        assert shown[0] == "Switch DHCP snooping is enabled"
        assert shown[-2:] == [
            "GigabitEthernet0/1         yes        unlimited",
            "GigabitEthernet0/2         no         15",
        ]
        _configure(lab, "SW2", "no ip dhcp snooping vlan 10", "int g0/1",
                   "no ip dhcp snooping trust")
        assert "snooping" not in "\n".join(
            line for line in CliSession(lab, "SW2").execute("show running-config").splitlines()
            if line != "ip dhcp snooping" and "limit rate" not in line
            and "information option" not in line
        )

    def test_binding_table(self, lab: NetworkState) -> None:
        binding = "show ip dhcp snooping binding"
        assert CliSession(lab, "SW2").execute(binding).endswith("Total number of bindings: 0")
        _configure(lab, "SW2", *SW2)
        _configure(lab, "SW1", *SW1)
        CliSession(lab, "PC-A").execute("ip address dhcp")
        rows = CliSession(lab, "SW2").execute(binding).splitlines()
        assert rows[2].split()[1:] == ["192.168.10.11", "86400", "dhcp-snooping", "10",
                                       "GigabitEthernet0/2"]
        assert rows[-1] == "Total number of bindings: 1"

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(lab, "SW2", *SW2)
        save_session("lab", "SW2", lab, 1)
        restored = load_session("lab")[1]
        assert CliSession(restored, "SW2").execute("show running-config") == (
            CliSession(lab, "SW2").execute("show running-config")
        )
