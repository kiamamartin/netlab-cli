"""CDP and LLDP: commands, who lists whom, show output and the running configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.discovery import neighbors, why_not_seen
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "switching" / "ccna-cdp-001.yaml"
)
R1 = ["lldp run", "int g0/0/1", "no cdp enable", "no lldp transmit"]
SW1 = ["lldp run"]
SW2 = ["cdp run", "lldp run"]


@pytest.fixture()
def lab() -> NetworkState:
    return build_initial_state(LAB)


def _run(state: NetworkState, device: str, *commands: str) -> list[str]:
    session = CliSession(state, device)
    return [session.execute(command) for command in ("enable", "conf t", *commands)][2:]


def _configure(state: NetworkState, device: str, *commands: str) -> None:
    outputs = _run(state, device, *commands)
    assert outputs == [""] * len(commands), outputs


def _lists(state: NetworkState, device: str, protocol: str) -> list[str]:
    found = neighbors(state, state.device(device), protocol)  # type: ignore[arg-type]
    return sorted(entry.device.node_id for entry in found)


def _show(state: NetworkState, device: str, command: str) -> str:
    return CliSession(state, device).execute(command)


class TestWhoListsWhom:
    def test_cdp_runs_by_default_and_needs_both_ends(self, lab: NetworkState) -> None:
        assert _lists(lab, "R1", "cdp") == ["ISP", "SW1"]
        assert _lists(lab, "SW1", "cdp") == ["R1"]  # SW2 has no cdp run
        assert why_not_seen(lab, lab.device("SW1"), "SW2", "cdp") == (
            "CDP is off on SW2 (cdp run)"
        )
        assert _lists(lab, "SW2", "cdp") == []
        _configure(lab, "SW2", "cdp run")
        assert _lists(lab, "SW1", "cdp") == ["R1", "SW2"]

    def test_pcs_take_no_part(self, lab: NetworkState) -> None:
        _configure(lab, "SW2", *SW2)
        assert _lists(lab, "SW2", "cdp") == ["SW1"]
        assert _lists(lab, "PC-A", "cdp") == []

    def test_no_cdp_enable_works_both_ways(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "int g0/0/1", "no cdp enable")
        assert _lists(lab, "ISP", "cdp") == []
        assert _lists(lab, "R1", "cdp") == ["SW1"]
        assert why_not_seen(lab, lab.device("ISP"), "R1", "cdp") == (
            "CDP is off on R1 Gi0/0/1 (cdp enable)"
        )

    def test_lldp_goes_one_way_at_a_time(self, lab: NetworkState) -> None:
        assert _lists(lab, "ISP", "lldp") == []  # R1 does not run it
        _configure(lab, "R1", "lldp run")
        assert _lists(lab, "ISP", "lldp") == ["R1"]
        assert _lists(lab, "R1", "lldp") == ["ISP"]
        _configure(lab, "R1", "int g0/0/1", "no lldp transmit")
        assert _lists(lab, "ISP", "lldp") == []
        assert _lists(lab, "R1", "lldp") == ["ISP"]  # it still takes the ISP's in
        _configure(lab, "R1", "int g0/0/1", "no lldp receive")
        assert _lists(lab, "R1", "lldp") == []
        assert why_not_seen(lab, lab.device("R1"), "ISP", "lldp") == (
            "R1 Gi0/0/1 does not take LLDP in (lldp receive)"
        )

    def test_a_down_link_shows_nothing(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "int g0/0/0", "shutdown")
        assert _lists(lab, "SW1", "cdp") == []
        assert why_not_seen(lab, lab.device("SW1"), "R1", "cdp") == (
            "the link SW1 Gi0/1 - R1 Gi0/0/0 is down"
        )
        assert why_not_seen(lab, lab.device("SW1"), "ISP", "cdp") == (
            "no cable runs between SW1 and ISP"
        )

    def test_the_hostname_is_the_device_id(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "hostname CORE")
        assert "CORE " in _show(lab, "R1", "show cdp neighbors")


class TestShow:
    def test_show_cdp(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "cdp timer 30", "cdp holdtime 90")
        assert _show(lab, "R1", "show cdp").splitlines()[1:3] == [
            "        Sending CDP packets every 30 seconds",
            "        Sending a holdtime value of 90 seconds",
        ]
        assert _show(lab, "SW2", "show cdp") == "% CDP is not enabled"
        assert _show(lab, "SW2", "show lldp neighbors") == "% LLDP is not enabled"

    def test_cdp_neighbors(self, lab: NetworkState) -> None:
        rows = _show(lab, "R1", "show cdp neighbors").splitlines()
        assert rows[5].split() == ["SW1", "Gig", "0/0/0", "180", "S", "I", "WS-C2960-",
                                   "Gig", "0/1"]
        assert rows[6].split() == ["ISP", "Gig", "0/0/1", "180", "R", "B", "S", "I",
                                   "ISR4321", "Gig", "0/0/0"]
        assert rows[-1] == "Total cdp entries displayed : 2"

    def test_cdp_neighbors_detail(self, lab: NetworkState) -> None:
        detail = _show(lab, "SW1", "show cdp neighbors detail").splitlines()
        assert "Device ID: R1" in detail
        assert "  IP address: 192.168.1.1" in detail
        assert (
            "Platform: cisco ISR4321,  Capabilities: Router Source-Route-Bridge Switch IGMP "
            in detail
        )
        assert (
            "Interface: GigabitEthernet0/1,  Port ID (outgoing port): GigabitEthernet0/0/0"
            in detail
        )
        _configure(lab, "SW2", "cdp run")
        detail = _show(lab, "SW1", "show cdp neighbors detail").splitlines()
        assert "  IP address: 192.168.1.3" in detail  # a switch shows its VLAN interface
        assert "Native VLAN: 1" in detail

    def test_lldp(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "lldp run", "lldp timer 10")
        _configure(lab, "SW1", "lldp run")
        assert _show(lab, "R1", "show lldp").splitlines()[2] == (
            "    LLDP advertisements are sent every 10 seconds"
        )
        rows = _show(lab, "SW1", "show lldp neighbors").splitlines()
        assert rows[5].split() == ["R1", "Gi0/1", "120", "R", "Gi0/0/0"]
        assert rows[-1] == "Total entries displayed: 1"
        detail = _show(lab, "SW1", "show lldp neighbors detail").splitlines()
        assert "System Name: R1" in detail
        assert "Port Description: LAN" in detail
        assert "    IP: 192.168.1.1" in detail

    def test_abbreviations(self, lab: NetworkState) -> None:
        assert _show(lab, "R1", "sh cd nei") == _show(lab, "R1", "show cdp neighbors")
        assert _run(lab, "SW2", "cd run", "ll ru") == ["", ""]


class TestCommands:
    @pytest.mark.parametrize(
        "command",
        ["cdp", "cdp timer", "cdp timer 4", "cdp holdtime 300", "cdp run now", "lldp timer x",
         "cdp transmit", "lldp", "no cdp timer 30"],
    )
    def test_global_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "R1", command)[0].startswith("%")

    def test_port_and_global_commands_in_their_place(self, lab: NetworkState) -> None:
        assert _run(lab, "R1", "cdp enable")[0].startswith("%")
        assert _run(lab, "SW1", "int vlan 1", "no cdp enable")[1].startswith("%")
        assert _run(lab, "R1", "int g0/0/0", "lldp transmit")[1] == ""

    def test_pcs_have_none(self, lab: NetworkState) -> None:
        assert CliSession(lab, "PC-A").execute("show cdp neighbors").startswith("%")

    def test_running_config(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1, "no lldp receive", "exit", "cdp timer 20",
                   "lldp holdtime 60", "no cdp run")
        config = _show(lab, "R1", "show running-config").splitlines()
        assert config[config.index("hostname R1") + 1 :][:4] == [
            "cdp timer 20", "lldp holdtime 60", "no cdp run", "lldp run",
        ]
        tail = config[config.index("interface GigabitEthernet0/0/1") :]
        assert tail[2:5] == [" no cdp enable", " no lldp transmit", " no lldp receive"]
        _configure(lab, "R1", "cdp run", "no lldp run", "no cdp timer", "no lldp holdtime",
                   "int g0/0/1", "cdp enable", "lldp transmit", "lldp receive")
        config = _show(lab, "R1", "show running-config")
        assert "cdp" not in config and "lldp" not in config

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(lab, "R1", *R1, "exit", "cdp timer 20")
        save_session("lab", "R1", lab, 1)
        restored = load_session("lab")[1]
        assert _show(restored, "R1", "show running-config") == (
            _show(lab, "R1", "show running-config")
        )
        assert _lists(restored, "ISP", "cdp") == []
