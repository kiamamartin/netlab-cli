"""Address translation: static, pool and overload, commands and output."""

from __future__ import annotations

from ipaddress import IPv4Address
from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.reachability import (
    can_ping,
    connect_to_port,
    seen_as,
    why_not_at,
    why_unreachable,
)
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "services" / "ccna-nat-001.yaml"
)
INVALID = "% Invalid input detected at '^' marker."
INET = "198.51.100.10"
SIDES = ["int gi0/0/0", "ip nat inside", "int gi0/0/1", "ip nat inside",
         "int gi0/0/2", "ip nat inside", "int gi0/0/3", "ip nat outside"]
PAT = ["access-list 1 permit 192.168.10.0 0.0.0.255",
       "ip nat inside source list 1 interface gi0/0/3 overload"]
POOL = ["access-list 2 permit 192.168.20.0 0.0.0.255",
        "ip nat pool B 203.0.113.4 203.0.113.6 netmask 255.255.255.240",
        "ip nat inside source list 2 pool B"]
STATIC = ["ip nat inside source static 192.168.30.10 203.0.113.10"]


@pytest.fixture()
def state() -> NetworkState:
    return build_initial_state(LAB)


@pytest.fixture()
def running(state: NetworkState) -> NetworkState:
    _configure(state, *SIDES, *PAT, *POOL, *STATIC)
    return state


def _configure(state: NetworkState, *commands: str, device: str = "R1") -> CliSession:
    session = CliSession(state, device)
    for command in ("enable", "conf t", *commands):
        assert session.execute(command) == "", command
    return session


def _show(state: NetworkState, device: str, command: str) -> str:
    return CliSession(state, device).execute(command)


def _seen(state: NetworkState, source: str) -> list[str]:
    return [str(address) for address in seen_as(state, source, "INET")[0]]


def _rows(state: NetworkState) -> list[list[str]]:
    return [row.split() for row in _show(state, "R1", "sh ip nat tr").splitlines()[1:]]


class TestTraffic:
    def test_every_kind(self, running: NetworkState) -> None:
        assert _seen(running, "PC-A") == ["203.0.113.2"]
        assert _seen(running, "PC-B") == ["203.0.113.4"]
        assert _seen(running, "SRV1") == ["203.0.113.10"]
        assert all(can_ping(running, host, INET) for host in ("PC-A", "PC-B", "SRV1"))

    def test_without_nat_no_answer_comes_back(self, state: NetworkState) -> None:
        assert _seen(state, "PC-A") == ["192.168.10.10"]
        assert not can_ping(state, "PC-A", INET)

    def test_only_static_addresses_work_from_outside(self, running: NetworkState) -> None:
        assert connect_to_port(running, "INET", "203.0.113.10", 80)
        assert not can_ping(running, "INET", "203.0.113.4")
        assert "only uses 203.0.113.4 for traffic that starts inside" in str(
            why_not_at(running, "INET", IPv4Address("203.0.113.4"), "PC-B")
        )
        assert can_ping(running, "INET", "203.0.113.2")  # R1 itself

    def test_inside_to_inside_is_left_alone(self, running: NetworkState) -> None:
        assert [str(a) for a in seen_as(running, "PC-A", "SRV1")[0]] == ["192.168.10.10"]
        assert can_ping(running, "PC-A", "192.168.30.10")

    def test_a_small_pool_runs_out(self, running: NetworkState) -> None:
        session = _configure(
            running,
            "no ip nat inside source list 1 interface gi0/0/3 overload",
            "access-list 2 permit 192.168.10.0 0.0.0.255",
            "ip nat pool B 203.0.113.4 203.0.113.4 netmask 255.255.255.240",
        )
        assert can_ping(running, "PC-A", INET)
        assert "pool B on R1 has no address left for 192.168.20.10" in str(
            why_unreachable(running, "PC-B", "INET")
        )
        session.execute("ip nat inside source list 2 pool B overload")
        assert _seen(running, "PC-A") == _seen(running, "PC-B") == ["203.0.113.4"]
        assert can_ping(running, "PC-B", INET)

    def test_a_pool_skips_static_addresses(self, running: NetworkState) -> None:
        _configure(running, "ip nat inside source static 192.168.30.11 203.0.113.4")
        assert _seen(running, "PC-B") == ["203.0.113.5"]

    def test_access_lists_see_outside_addresses_on_the_outside(
        self, running: NetworkState
    ) -> None:
        session = _configure(
            running, "access-list 101 permit ip host 203.0.113.2 any",
            "access-list 102 permit icmp any host 203.0.113.2",
            "int gi0/0/3", "ip access-group 101 out", "ip access-group 102 in",
        )
        assert can_ping(running, "PC-A", INET)
        assert not can_ping(running, "PC-B", INET)
        session.execute("ip access-group 1 out")  # permits the inside address
        assert not can_ping(running, "PC-A", INET)


    def test_an_outside_interface_without_an_address(self, running: NetworkState) -> None:
        _configure(running, "int gi0/0/3", "no ip address")
        assert not can_ping(running, "INET", "203.0.113.10")
        assert not can_ping(running, "PC-A", INET)


class TestReasons:
    @pytest.mark.parametrize(
        ("commands", "reason"),
        [
            (["int gi0/0/0", "no ip nat inside"], "R1 Gi0/0/0 is not marked ip nat inside"),
            (["int gi0/0/3", "no ip nat outside"], "R1 Gi0/0/3 is not marked ip nat outside"),
            (["no access-list 1"], "access list 1 on R1 does not exist or is empty"),
            (["no access-list 1", "access-list 1 permit 10.0.0.0 0.0.0.255"],
             "access list 1 on R1 does not permit 192.168.10.10"),
            (["ip nat inside source list 1 pool NONE"], "pool NONE does not exist on R1"),
            (["no ip nat inside source list 1 interface gi0/0/3 overload",
              "no ip nat inside source list 2 pool B"],
             "no ip nat inside source command on R1 covers 192.168.10.10"),
        ],
    )
    def test_why_nothing_comes_back(
        self, running: NetworkState, commands: list[str], reason: str
    ) -> None:
        _configure(running, *commands)
        assert str(why_unreachable(running, "PC-A", "INET")).endswith(f"({reason})")
        assert seen_as(running, "PC-A", "INET")[1] == reason


class TestCommands:
    @pytest.mark.parametrize(
        ("command", "output"),
        [
            ("ip nat inside source static 1.1.1.1", "% Incomplete command."),
            ("ip nat inside source static 1.1.1.1 x", INVALID),
            ("ip nat inside source static 192.168.30.10 203.0.113.11", "% A similar static"),
            ("ip nat inside source static 192.168.30.11 203.0.113.10", "% A similar static"),
            ("no ip nat inside source static 1.1.1.1 2.2.2.2", "% Translation not found"),
            ("ip nat inside source list 1", "% Incomplete command."),
            ("ip nat inside source list 1 pool", "% Incomplete command."),
            ("ip nat inside source list 1 pool A B", INVALID),
            ("ip nat inside source list 1 interface gi9/9 overload", "%"),
            ("no ip nat inside source list 9 pool B", "% Dynamic mapping not found"),
            ("ip nat pool X 1.1.1.1 1.1.1.2", "% Incomplete command."),
            ("ip nat pool X 1.1.1.1 1.1.1.2 netmask 0.0.0.255", INVALID),
            ("ip nat pool X 1.1.1.1 1.1.1.2 prefix-length 33", INVALID),
            ("ip nat pool X 1.1.1.9 1.1.1.2 prefix-length 24", "% The first address"),
            ("ip nat pool X 1.1.1.1 1.1.2.2 prefix-length 24", "% Start and end addresses"),
            ("no ip nat pool B", "% Pool B in use, cannot destroy"),
            ("no ip nat pool X", "% Pool X not found"),
        ],
    )
    def test_mistakes_change_nothing(
        self, running: NetworkState, command: str, output: str
    ) -> None:
        session = _configure(running)
        before = running.model_dump_json()
        assert session.execute(command).startswith(output)
        assert running.model_dump_json() == before

    def test_no_removes_only_the_side_it_names(self, running: NetworkState) -> None:
        _configure(running, "int gi0/0/0", "no ip nat outside")
        assert running.get_interface("R1", "Gi0/0/0").nat == "inside"

    def test_only_on_routers(self, state: NetworkState) -> None:
        assert _show(state, "PC-A", "show ip nat translations").startswith(INVALID)

    def test_pasting_the_running_config_back(self, running: NetworkState) -> None:
        config = [
            line
            for line in _show(running, "R1", "show running-config").splitlines()
            if line.strip().startswith(("interface", "ip nat", "access-list"))
        ]
        other = build_initial_state(LAB)
        _configure(other, *config)
        assert other.model_dump_json() == running.model_dump_json()


class TestOutput:
    def test_translations_appear_with_traffic(self, running: NetworkState) -> None:
        static = ["---", "203.0.113.10", "192.168.30.10", "---", "---"]
        assert _rows(running) == [static]
        for _ in range(2):  # the second time changes nothing
            _show(running, "PC-A", f"ping {INET}")
            _show(running, "PC-A", f"telnet {INET} 80")
        assert _rows(running) == [
            static,
            ["icmp", "203.0.113.2:1", "192.168.10.10:1", f"{INET}:1", f"{INET}:1"],
            ["tcp", "203.0.113.2:49152", "192.168.10.10:49152", f"{INET}:80", f"{INET}:80"],
        ]
        assert CliSession(running, "R1").execute("clear ip nat translation *").startswith("%")
        session = CliSession(running, "R1")
        session.execute("enable")
        assert session.execute("clear ip nat translation *") == ""
        assert _rows(running) == [static]

    def test_hosts_that_share_an_address_get_their_own_port(
        self, running: NetworkState
    ) -> None:
        _configure(running, "access-list 1 permit 192.168.20.0 0.0.0.255")
        for host in ("PC-A", "PC-B"):
            _show(running, host, f"ping {INET}")
        assert [row[1:3] for row in _rows(running)[1:]] == [
            ["203.0.113.2:1", "192.168.10.10:1"],
            ["203.0.113.2:2", "192.168.20.10:1"],
        ]

    def test_grading_leaves_no_trace(self, running: NetworkState) -> None:
        before = running.model_dump_json()
        why_unreachable(running, "PC-A", "INET")
        assert running.model_dump_json() == before

    def test_statistics(self, running: NetworkState) -> None:
        shown = _show(running, "R1", "show ip nat statistics")
        assert "Total active translations: 1 (1 static, 0 dynamic)" in shown
        assert "Outside interfaces:\n  GigabitEthernet0/0/3" in shown
        assert "pool B: 203.0.113.4 to 203.0.113.6, 3 in total" in shown

    def test_saved_and_loaded(
        self, running: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _show(running, "PC-A", f"ping {INET}")
        save_session("lab", "R1", running)
        _snapshot, loaded = load_session("lab")
        assert loaded.model_dump_json() == running.model_dump_json()
