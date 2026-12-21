"""NTP, syslog and SNMP: commands, what works across the network, show and the config."""

from __future__ import annotations

from datetime import UTC, datetime
from ipaddress import IPv4Address
from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.ios.monitoring import show_clock
from netlab.network.monitoring import Sync, ntp_sync, snmp_refusal, syslog_problem
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "services" / "ccna-mon-001.yaml"
)
SRV1 = IPv4Address("10.0.20.100")
R1 = [
    "ntp server 10.0.20.100", "logging host 10.0.20.100", "logging trap warnings",
    "access-list 10 permit host 10.0.20.100", "snmp-server community NETVIEW RO 10",
    "no snmp-server community public",
]
SW1 = [
    "ntp server 192.168.1.1", "logging host 10.0.20.100", "logging trap warnings",
    "ip default-gateway 192.168.1.1",
]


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


def _sync(state: NetworkState, device: str) -> Sync | str:
    return ntp_sync(state, state.device(device))  # type: ignore[arg-type]


class TestNtp:
    def test_nothing_configured(self, lab: NetworkState) -> None:
        assert _sync(lab, "R1") == "R1 has no NTP server (ntp server)"

    def test_a_server_is_a_reference_clock(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "ntp server 10.0.20.100")
        assert _sync(lab, "R1") == Sync(2, "10.0.20.100")

    def test_a_router_serves_only_once_it_has_the_time(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "ntp server 192.168.1.1")
        assert _sync(lab, "SW1") == (
            "NTP server 192.168.1.1 (R1) is not synchronized itself: "
            "R1 has no NTP server (ntp server)"
        )
        _configure(lab, "R1", "ntp server 10.0.20.100")
        assert _sync(lab, "SW1") == Sync(3, "192.168.1.1")

    def test_ntp_master(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "ntp master")
        assert _sync(lab, "R1") == Sync(8, "127.127.1.1")
        _configure(lab, "SW1", "ntp server 192.168.1.1")
        assert _sync(lab, "SW1") == Sync(9, "192.168.1.1")
        assert _show(lab, "R1", "show ntp status").startswith(
            "Clock is synchronized, stratum 8, reference is .LOCL."
        )

    def test_the_lowest_stratum_wins(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "ntp master 3", "ntp server 10.0.20.100")
        assert _sync(lab, "R1") == Sync(2, "10.0.20.100")

    def test_two_devices_asking_each_other(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "ntp server 192.168.1.2")
        _configure(lab, "SW1", "ntp server 192.168.1.1")
        assert "takes its time from this device in turn" in str(_sync(lab, "R1"))

    def test_a_pc_serves_no_time(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "ntp server 192.168.1.10")
        assert _sync(lab, "R1") == "NTP server 192.168.1.10 (PC-A) is a PC: it serves no time"

    def test_an_unreachable_server(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "ntp server 10.0.20.100")
        assert _sync(lab, "SW1") == (
            "NTP server 10.0.20.100 gives no answer: SW1 has no default gateway"
        )
        _configure(lab, "SW1", "ip default-gateway 192.168.1.1")
        assert _sync(lab, "SW1") == Sync(2, "10.0.20.100")

    def test_show_ntp_associations(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "ntp server 10.0.20.100", "ntp server 10.0.20.99")
        rows = _show(lab, "R1", "show ntp associations").splitlines()
        assert rows[1].split()[:4] == ["*~10.0.20.100", ".GPS.", "1", "12"]
        assert rows[2].split()[:4] == ["~10.0.20.99", ".INIT.", "16", "-"]

    def test_show_clock(self, lab: NetworkState) -> None:
        router = lab.device("R1")
        now = datetime(2026, 12, 21, 14, 5, 9, 250000, tzinfo=UTC)
        assert show_clock(lab, router, now) == "*14:05:09.250 UTC Mon Dec 21 2026"  # type: ignore[arg-type]
        _configure(lab, "R1", "ntp server 10.0.20.100", "clock timezone EST -5")
        assert show_clock(lab, router, now) == "09:05:09.250 EST Mon Dec 21 2026"  # type: ignore[arg-type]
        _configure(lab, "R1", "clock timezone IST 5 30")
        assert show_clock(lab, router, now) == "19:35:09.250 IST Mon Dec 21 2026"  # type: ignore[arg-type]


class TestSyslog:
    def test_link_up_and_down(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "logging host 10.0.20.100", "logging trap 4")
        switch = lab.device("SW1")
        assert syslog_problem(lab, switch, SRV1) == (  # type: ignore[arg-type]
            "logs to 10.0.20.100 do not arrive: SW1 has no default gateway"
        )
        shown = _show(lab, "SW1", "show logging").splitlines()
        assert "    Trap logging: level warnings" in shown
        assert shown[-1] == "        Logging to 10.0.20.100  (udp port 514, link down)"
        _configure(lab, "SW1", "ip default-gateway 192.168.1.1")
        assert _show(lab, "SW1", "show logging").endswith("link up)")

    def test_a_router_collects_no_logs(self, lab: NetworkState) -> None:
        _configure(lab, "SW1", "logging host 192.168.1.1")
        assert syslog_problem(lab, lab.device("SW1"), IPv4Address("192.168.1.1")) == (  # type: ignore[arg-type]
            "192.168.1.1 is R1, which collects no logs"
        )

    def test_levels(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "logging trap notif", "logging buffered 8192 errors")
        shown = _show(lab, "R1", "show logging")
        assert "Trap logging: level notifications" in shown
        assert "Buffer logging:  level errors" in shown
        assert _run(lab, "R1", "logging trap loud")[0].startswith("%")
        assert _run(lab, "R1", "logging trap 8")[0].startswith("%")
        assert _run(lab, "R1", "logging buffered 100")[0].startswith("%")
        _configure(lab, "R1", "logging buffered")
        assert "Buffer logging:  level debugging" in _show(lab, "R1", "show logging")


class TestSnmp:
    def test_a_community_without_a_list_lets_everyone_read(self, lab: NetworkState) -> None:
        router = lab.device("R1")
        assert snmp_refusal(lab, "PC-A", router, "public") is None  # type: ignore[arg-type]
        assert snmp_refusal(lab, "PC-A", router, "NETVIEW") == "R1 has no SNMP community NETVIEW"  # type: ignore[arg-type]

    def test_an_access_list_lets_only_its_hosts_read(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        router = lab.device("R1")
        assert snmp_refusal(lab, "SRV1", router, "NETVIEW") is None  # type: ignore[arg-type]
        assert snmp_refusal(lab, "PC-A", router, "NETVIEW") == (  # type: ignore[arg-type]
            "access list 10 on community NETVIEW refuses 192.168.1.10"
        )

    def test_a_missing_list_lets_everyone_in(self, lab: NetworkState) -> None:
        _configure(lab, "R1", "snmp-server community NETVIEW RO 99")
        assert snmp_refusal(lab, "PC-A", lab.device("R1"), "NETVIEW") is None  # type: ignore[arg-type]

    def test_show_snmp(self, lab: NetworkState) -> None:
        assert _show(lab, "SW1", "show snmp") == "%SNMP agent not enabled"
        _configure(lab, "R1", *R1, "snmp-server location Rack 4, Room 2",
                   "snmp-server contact noc@example.com",
                   "snmp-server host 10.0.20.100 version 2c NETVIEW", "snmp-server enable traps")
        shown = _show(lab, "R1", "show snmp").splitlines()
        assert shown[1:3] == ["Contact: noc@example.com", "Location: Rack 4, Room 2"]
        assert _show(lab, "R1", "show snmp community").splitlines() == [
            "Community name: NETVIEW",
            "storage-type: nonvolatile        active    read-only",
            "        access-list: 10",
        ]
        assert _show(lab, "R1", "show snmp host").splitlines() == [
            "Notification host: 10.0.20.100\tudp-port: 162\ttype: trap",
            "user: NETVIEW\tsecurity model: v2c",
        ]

    @pytest.mark.parametrize(
        "command",
        ["snmp-server community", "snmp-server community A RO 10 11",
         "snmp-server host 10.0.20.100", "snmp-server host 10.0.20.100 version 3 X",
         "snmp-server host nowhere X", "no snmp-server community NOPE",
         "no snmp-server host 10.0.20.1"],
    )
    def test_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "R1", command)[0].startswith("%")


class TestCommands:
    @pytest.mark.parametrize(
        "command",
        ["ntp server", "ntp server ten", "ntp master 16", "no ntp server 10.0.20.1",
         "clock timezone EST", "clock timezone EST -30", "clock timezone EST 1 60",
         "logging host x", "no logging host 10.0.20.100"],
    )
    def test_mistakes(self, lab: NetworkState, command: str) -> None:
        assert _run(lab, "R1", command)[0].startswith("%")

    def test_only_switches_take_a_default_gateway_here(self, lab: NetworkState) -> None:
        assert _run(lab, "R1", "ip default-gateway 192.168.1.9")[0].startswith("%")
        _configure(lab, "SW1", "ip default-gateway 192.168.1.1", "no ip default-gateway")
        assert lab.device("SW1").default_gateway is None  # type: ignore[attr-defined]

    def test_pcs_have_none(self, lab: NetworkState) -> None:
        assert _show(lab, "PC-A", "show ntp status").startswith("%")

    def test_running_config_round_trip(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1, "ntp master 3", "clock timezone EST -5",
                   "logging buffered warnings", "snmp-server location Rack 4",
                   "snmp-server host 10.0.20.100 version 2c NETVIEW", "snmp-server enable traps")
        _configure(lab, "SW1", *SW1)
        config = _show(lab, "R1", "show running-config").splitlines()
        assert config[config.index("hostname R1") + 1 :][:10] == [
            "clock timezone EST -5 0",
            "logging buffered warnings",
            "logging trap warnings",
            "logging host 10.0.20.100",
            "snmp-server community NETVIEW RO 10",
            "snmp-server location Rack 4",
            "snmp-server enable traps",
            "snmp-server host 10.0.20.100 version 2c NETVIEW",
            "ntp master 3",
            "ntp server 10.0.20.100",
        ]
        assert "ip default-gateway 192.168.1.1" in _show(lab, "SW1", "show running-config")
        # The lines paste back as they are.
        fresh = build_initial_state(LAB)
        _configure(fresh, "R1", "no snmp-server community public", *[
            line for line in config[config.index("hostname R1") + 1 :]
            if not line.startswith(("interface", " ", "!"))
        ])
        assert _show(fresh, "R1", "show running-config") == "\n".join(config)
        _configure(lab, "R1", "no ntp server 10.0.20.100", "no ntp master", "no clock timezone",
                   "no logging trap", "no logging buffered", "no logging host 10.0.20.100",
                   "no snmp-server community NETVIEW", "no snmp-server location",
                   "no snmp-server host 10.0.20.100", "no snmp-server enable traps")
        config = _show(lab, "R1", "show running-config")
        assert all(word not in config for word in ("ntp", "logging", "snmp", "clock"))

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(lab, "R1", *R1)
        _configure(lab, "SW1", *SW1)
        save_session("lab", "R1", lab, 1)
        restored = load_session("lab")[1]
        for device in ("R1", "SW1"):
            assert _show(restored, device, "show running-config") == (
                _show(lab, device, "show running-config")
            )
        assert _sync(restored, "SW1") == Sync(3, "192.168.1.1")
