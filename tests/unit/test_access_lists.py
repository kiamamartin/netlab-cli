"""Access lists: how they are typed, which packets they stop, and what is shown."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network.reachability import (
    Traffic,
    can_ping,
    connect_to_port,
    stopped_by_access_list,
    why_unreachable,
)
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "security" / "ccna-acl-001.yaml"
)
SRV1, PC_A, PC_B, INET = "192.168.30.10", "192.168.10.10", "192.168.20.10", "203.0.113.10"
INVALID = "% Invalid input detected at '^' marker."


@pytest.fixture()
def state() -> NetworkState:
    return build_initial_state(LAB)


def _session(state: NetworkState, device: str = "R1") -> CliSession:
    session = CliSession(state, device)
    session.execute("enable")
    if device == "R1":
        session.execute("conf t")
    return session


def _configure(state: NetworkState, *commands: str) -> CliSession:
    session = _session(state)
    for command in commands:
        assert session.execute(command) == "", command
    return session


def _apply(state: NetworkState, port: str, direction: str, *entries: str) -> None:
    """Entries of list 100 (or 10 for standard ones), applied to a port."""
    name = "10" if " ip " not in f" {entries[0]} " and entries[0].count(" ") < 3 else "100"
    _configure(
        state, *(f"access-list {name} {entry}" for entry in entries),
        f"int {port}", f"ip access-group {name} {direction}",
    )


GUEST = "gi0/0/1"


class TestFiltering:
    def test_standard_list_looks_at_the_source(self, state: NetworkState) -> None:
        _apply(state, "gi0/0/2", "out", "deny 192.168.20.0 0.0.0.255", "permit any")
        assert not can_ping(state, "PC-B", SRV1)
        assert can_ping(state, "PC-A", SRV1)
        assert can_ping(state, "PC-B", INET)

    def test_everything_else_is_denied(self, state: NetworkState) -> None:
        _apply(state, "gi0/0/2", "out", "permit host 192.168.10.10")
        assert can_ping(state, "PC-A", SRV1)
        assert why_unreachable(state, "PC-B", "SRV1") == (
            "access list 10 (out on R1 Gi0/0/2) stops traffic from 192.168.20.10 to "
            "192.168.30.10: no entry permits it"
        )

    def test_the_first_match_decides(self, state: NetworkState) -> None:
        _apply(state, GUEST, "in", "permit ip any any", f"deny ip any host {SRV1}")
        assert can_ping(state, "PC-B", SRV1)

    def test_replies_are_filtered_too(self, state: NetworkState) -> None:
        _apply(state, GUEST, "in", "deny ip any 192.168.10.0 0.0.0.255", "permit ip any any")
        assert why_unreachable(state, "PC-A", "PC-B") == (
            "PC-B cannot reply: access list 100 (in on R1 Gi0/0/1) stops traffic from "
            "192.168.20.10 to 192.168.10.10: entry 10 denies it"
        )
        assert stopped_by_access_list(state, "PC-A", "PC-B")

    def test_echo_replies_can_be_let_back(self, state: NetworkState) -> None:
        _apply(state, GUEST, "in", "permit icmp any any echo-reply", "deny ip any any")
        assert can_ping(state, "PC-A", PC_B)
        assert not can_ping(state, "PC-B", PC_A)

    def test_established_lets_answers_back(self, state: NetworkState) -> None:
        _apply(state, "gi0/0/2", "in", "permit tcp any any established")
        assert connect_to_port(state, "PC-A", SRV1, 80) is True
        assert not can_ping(state, "PC-A", SRV1)

    def test_out_spares_what_the_router_sends_itself(self, state: NetworkState) -> None:
        _apply(state, "gi0/0/2", "out", "deny ip any any")
        assert can_ping(state, "R1", SRV1)
        assert not can_ping(state, "PC-A", SRV1)

    def test_in_also_guards_the_router_itself(self, state: NetworkState) -> None:
        _apply(state, GUEST, "in", "deny ip any any")
        assert not can_ping(state, "PC-B", "192.168.20.1")
        assert not can_ping(state, "R1", PC_B)  # the reply comes in there

    def test_ports(self, state: NetworkState) -> None:
        _apply(state, GUEST, "in", f"permit tcp any host {SRV1} eq www")
        assert connect_to_port(state, "PC-B", SRV1, 80) is True
        assert connect_to_port(state, "PC-B", SRV1, 443) is None
        assert why_unreachable(state, "PC-B", "SRV1", Traffic("udp", 80)) is not None
        assert not can_ping(state, "PC-B", SRV1)

    def test_source_port_of_the_reply(self, state: NetworkState) -> None:
        _apply(state, "gi0/0/2", "in", f"permit tcp host {SRV1} eq 80 any")
        assert connect_to_port(state, "PC-B", SRV1, 80) is True
        assert connect_to_port(state, "PC-B", SRV1, 22) is None

    def test_wildcards_need_not_be_contiguous(self, state: NetworkState) -> None:
        # Any third octet, last octet 10: PC-A and PC-B, not a .11 address.
        _apply(state, "gi0/0/2", "out", "permit 192.168.0.10 0.0.255.0")
        assert can_ping(state, "PC-B", SRV1)
        _session(state, "PC-B").execute("ip address 192.168.20.11 255.255.255.0")
        assert not can_ping(state, "PC-B", SRV1)

    @pytest.mark.parametrize("setup", [(), ("ip access-list extended LATER",),
                                       ("ip access-list extended LATER", "remark soon")])
    def test_a_list_without_entries_stops_nothing(
        self, state: NetworkState, setup: tuple[str, ...]
    ) -> None:
        _configure(state, *setup, f"int {GUEST}", "ip access-group LATER in")
        assert can_ping(state, "PC-B", SRV1)

    def test_taking_it_off_the_interface(self, state: NetworkState) -> None:
        _apply(state, GUEST, "in", "deny ip any any")
        _configure(state, f"int {GUEST}", "no ip access-group 100 out")
        assert not can_ping(state, "PC-B", SRV1)
        _configure(state, f"int {GUEST}", "no ip access-group 100 in")
        assert can_ping(state, "PC-B", SRV1)

    def test_a_fault_is_not_an_access_list(self, state: NetworkState) -> None:
        _configure(state, "int gi0/0/2", "shutdown")
        assert why_unreachable(state, "PC-B", "SRV1") is not None
        assert not stopped_by_access_list(state, "PC-B", "SRV1")


class TestNamedLists:
    def test_prompts_and_numbers(self, state: NetworkState) -> None:
        session = _configure(
            state, "ip access-list extended GUESTS", "deny icmp any any", "permit ip any any",
            "15 remark web is fine", "17 permit tcp any any eq 80",
        )
        assert session.prompt() == "R1(config-ext-nacl)#"
        assert session.execute("do show access-lists").splitlines() == [
            "Extended IP access list GUESTS",
            "    10 deny icmp any any",
            "    17 permit tcp any any eq www",
            "    20 permit ip any any",
        ]
        assert session.execute("no 10") == ""
        assert session.execute("no permit ip any any") == ""
        assert session.execute("permit udp any any eq domain") == ""
        assert "27 permit udp any any eq domain" in session.execute("do sh ip access-l GUESTS")
        assert session.execute("ip access-list standard HOSTS") == ""
        assert session.prompt() == "R1(config-std-nacl)#"
        assert session.execute("exit") == ""
        assert session.prompt() == "R1(config)#"

    @pytest.mark.parametrize(
        ("command", "output"),
        [
            ("10 permit ip any any", "% Duplicate sequence number"),
            ("no 99", "% No matching entry to delete"),
            ("no deny ip any any", "% No matching entry to delete"),
            ("0 permit ip any any", f"{INVALID}\n^"),
            ("15 exit", f"{INVALID}\n   ^"),
            ("15 no 10", f"{INVALID}\n   ^"),
            ("15", "% Incomplete command.\n  ^"),
            ("15 permit ip any bogus", f"{INVALID}\n" + " " * 17 + "^"),
            ("ip access-list standard GUESTS", "% GUESTS is already an extended access list"),
            ("no ip access-list standard GUESTS", "% GUESTS is already an extended access list"),
        ],
    )
    def test_mistakes_change_nothing(
        self, state: NetworkState, command: str, output: str
    ) -> None:
        session = _configure(state, "ip access-list extended GUESTS", "permit icmp any any")
        before = state.model_dump_json()
        assert session.execute(command) == output
        assert state.model_dump_json() == before
        assert session.prompt() == "R1(config-ext-nacl)#"


class TestNumberedLists:
    @pytest.mark.parametrize(
        ("command", "caret"),
        [
            ("access-list 200 permit any", 12),
            ("access-list 10 allow any", 15),
            ("access-list 10 permit 192.168.20.0 0.0.0", 35),
            ("access-list 10 permit ip any any", 22),
            ("access-list 100 permit any any", 23),
            ("access-list 100 permit icmp any any eq 80", 36),
            ("access-list 100 permit tcp any any eq web", 38),
            ("access-list 100 permit tcp any any eq 70000", 38),
            ("ip access-list standard 100", 24),
            ("ip access-list basic X", 15),
        ],
    )
    def test_the_caret_points_at_the_mistake(
        self, state: NetworkState, command: str, caret: int
    ) -> None:
        assert _session(state).execute(command) == f"{INVALID}\n{' ' * caret}^"

    @pytest.mark.parametrize(
        "command",
        ["access-list 10", "access-list 10 permit", "access-list 10 permit host",
         "access-list 100 permit ip any", "access-list 100 permit tcp any any eq",
         "access-list 100 permit ip 192.168.20.0", "access-list 10 remark",
         "ip access-list extended"],
    )
    def test_incomplete(self, state: NetworkState, command: str) -> None:
        assert _session(state).execute(command).startswith("% Incomplete command.")

    def test_interface_command_mistakes(self, state: NetworkState) -> None:
        session = _configure(state, f"int {GUEST}")
        assert session.execute("ip access-group 100").startswith("% Incomplete command.")
        assert session.execute("ip access-group 100 both") == f"{INVALID}\n{' ' * 20}^"

    def test_no_deletes_the_whole_list(self, state: NetworkState) -> None:
        _configure(state, "access-list 10 permit any", "no access-list 10", "no access-list 11")
        assert state.device("R1").access_lists == {}  # type: ignore[attr-defined]

    def test_the_same_line_twice_is_kept_once(self, state: NetworkState) -> None:
        session = _configure(state, *["access-list 10 permit 192.168.20.7 0.0.0.255"] * 2)
        assert session.execute("do show access-lists").splitlines() == [
            "Standard IP access list 10",
            "    10 permit 192.168.20.0, wildcard bits 0.0.0.255",
        ]


def test_only_routers_have_them(state: NetworkState) -> None:
    assert _session(state, "PC-A").execute("show access-lists").startswith(INVALID)


class TestConfiguration:
    COMMANDS = (
        "access-list 10 remark Admin only",
        "access-list 10 permit 192.168.10.10",
        "access-list 100 permit tcp 192.168.20.0 0.0.0.255 host 192.168.30.10 eq www",
        "access-list 100 permit tcp any eq 443 any established",
        "access-list 100 deny icmp any any echo",
        "ip access-list extended GUESTS",
        " 5 deny udp any any eq snmp",
        " 10 permit ip any any",
    )

    def test_pasting_the_running_config_gives_the_same_network(
        self, state: NetworkState
    ) -> None:
        _configure(state, *self.COMMANDS, f"int {GUEST}", "ip access-group GUESTS in",
                   "ip access-group 10 out")
        running = _session(state).execute("do show running-config")
        for command in (*self.COMMANDS, " ip access-group GUESTS in", " ip access-group 10 out"):
            assert command in running.splitlines()
        other = build_initial_state(LAB)
        _configure(other, *running.split("!")[1].strip().splitlines())
        assert other.model_dump_json() == state.model_dump_json()

    def test_saved_and_loaded(
        self, state: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _apply(state, GUEST, "in", "deny ip any any")
        save_session("lab", "R1", state)
        _snapshot, loaded = load_session("lab")
        assert loaded.model_dump_json() == state.model_dump_json()
        assert not can_ping(loaded, "PC-B", SRV1)


class TestTelnet:
    @pytest.mark.parametrize(
        ("command", "result"),
        [
            (f"telnet {SRV1} 80", f"Trying {SRV1}, 80 ... Open"),
            (f"telnet {SRV1} www", f"Trying {SRV1}, 80 ... Open"),
            (f"telnet {SRV1}", f"Trying {SRV1}, 23 ... Open"),
            (f"telnet {PC_A} 80", "% Connection refused by remote host"),
            ("telnet 172.16.0.1 80", "% Connection timed out; remote host not responding"),
            (f"telnet {SRV1} 0", INVALID),
        ],
    )
    def test_results(self, state: NetworkState, command: str, result: str) -> None:
        assert result in _session(state, "PC-B").execute(command)

    def test_works_with_do(self, state: NetworkState) -> None:
        assert "Open" in _session(state).execute(f"do telnet {SRV1} 80")
