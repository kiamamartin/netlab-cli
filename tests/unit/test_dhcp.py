"""DHCP: who gets which address, what stops a request, and what is shown."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.devices.host import Host
from netlab.ios.machine import CliSession
from netlab.network.dhcp import why_no_address
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "services" / "ccna-dhcp-001.yaml"
)
INVALID = "% Invalid input detected at '^' marker."
FAILED = "% DHCP request failed: no answer."
POOL_1 = ["ip dhcp pool OFFICE1", "network 192.168.10.0 255.255.255.0",
          "default-router 192.168.10.1", "dns-server 203.0.113.53"]
POOL_2 = ["ip dhcp pool OFFICE2", "network 192.168.20.0 /24", "default-router 192.168.20.1"]
RELAY = ["int gi0/0/1", "ip helper-address 10.0.0.1"]


@pytest.fixture()
def state() -> NetworkState:
    return build_initial_state(LAB)


def _configure(state: NetworkState, device: str, *commands: str) -> CliSession:
    session = CliSession(state, device)
    for command in ("enable", "conf t", *commands):
        assert session.execute(command) == "", command
    return session


def _ask(state: NetworkState, host: str) -> str:
    """Ask for an address; returns it, or the error."""
    output = CliSession(state, host).execute("ip address dhcp")
    if output.startswith("%"):
        return output
    return str(_host(state, host).interfaces["Ethernet0"].ip_address)


def _host(state: NetworkState, name: str) -> Host:
    host = state.device(name)
    assert isinstance(host, Host)
    return host


def _why(state: NetworkState, name: str) -> str | None:
    host = _host(state, name)
    return why_no_address(state, host, host.interfaces["Ethernet0"])


def _clients(state: NetworkState) -> dict[str, str]:
    router = state.device("R1")
    return {b.client: str(b.address) for b in router.dhcp_bindings}  # type: ignore[attr-defined]


class TestLeases:
    def test_settings_arrive(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        output = CliSession(state, "PC-A").execute("ip address dhcp")
        assert [line.split(": ")[1] for line in output.splitlines()] == [
            "DHCP", "192.168.10.2", "255.255.255.0", "192.168.10.1", "203.0.113.53",
            state.device("PC-A").mac_address("Ethernet0"),
        ]

    def test_addresses_in_use_and_excluded_are_skipped(self, state: NetworkState) -> None:
        _configure(state, "R1", "ip dhcp excluded-address 192.168.10.1 192.168.10.10",
                   "ip dhcp excluded-address 192.168.10.12", *POOL_1)
        CliSession(state, "PC-B").execute("ip address 192.168.10.11 255.255.255.0")
        assert _ask(state, "PC-A") == "192.168.10.13"
        assert _ask(state, "PC-B") == "192.168.10.11"

    def test_asking_again_keeps_the_address(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        assert [_ask(state, pc) for pc in ("PC-A", "PC-B", "PC-B")] == [
            "192.168.10.2", "192.168.10.3", "192.168.10.3",
        ]
        assert _clients(state) == {"PC-A": "192.168.10.2", "PC-B": "192.168.10.3"}

    def test_a_changed_pool_counts_from_the_next_request(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        _ask(state, "PC-A")
        _configure(state, "R1", "ip dhcp excluded-address 192.168.10.1 192.168.10.10")
        assert _clients(state) == {"PC-A": "192.168.10.2"}
        assert _ask(state, "PC-A") == "192.168.10.11"
        assert _clients(state) == {"PC-A": "192.168.10.11"}

    @pytest.mark.parametrize(
        "command", ["no ip address", "ip address 192.168.10.99 255.255.255.0"]
    )
    def test_giving_it_back(self, state: NetworkState, command: str) -> None:
        _configure(state, "R1", *POOL_1)
        _ask(state, "PC-A")
        assert CliSession(state, "PC-A").execute(command) == ""
        host = _host(state, "PC-A")
        assert (_clients(state), host.uses_dhcp, host.default_gateway) == ({}, False, None)

    def test_a_static_gateway_survives_no_ip_address(self, state: NetworkState) -> None:
        session = CliSession(state, "PC-A")
        session.execute("ip default-gateway 192.168.10.1")
        session.execute("no ip address")
        assert str(_host(state, "PC-A").default_gateway) == "192.168.10.1"

    def test_a_failed_request_leaves_no_address(self, state: NetworkState) -> None:
        session = CliSession(state, "PC-A")
        session.execute("ip address 192.168.10.50 255.255.255.0")
        session.execute("ip default-gateway 192.168.10.1")
        assert session.execute("ip address dhcp") == FAILED
        host = _host(state, "PC-A")
        assert host.interfaces["Ethernet0"].ip_address is None
        assert host.default_gateway is None

    def test_a_huge_excluded_range_is_quick(self, state: NetworkState) -> None:
        _configure(state, "R1", "int gi0/0/1", "ip address 10.1.0.1 255.0.0.0",
                   "ip dhcp excluded-address 10.0.0.1 10.200.0.0",
                   "ip dhcp pool BIG", "network 10.0.0.0")
        assert _ask(state, "PC-A") == "10.200.0.1"


class TestRelay:
    def test_through_another_router(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1, *POOL_2)
        assert _ask(state, "PC-C") == FAILED
        _configure(state, "R2", *RELAY)
        assert _ask(state, "PC-C") == "192.168.20.2"

    def test_a_second_helper_is_tried(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_2)
        _configure(state, "R2", "int gi0/0/1", "ip helper-address 10.0.0.9",
                   "ip helper-address 10.0.0.1")
        assert _ask(state, "PC-C") == "192.168.20.2"

    def test_no_removes_one_or_all(self, state: NetworkState) -> None:
        session = _configure(state, "R2", "int gi0/0/1", "ip helper-address 10.0.0.9",
                             "ip helper-address 10.0.0.1", "no ip helper-address 10.0.0.9")
        addresses = state.get_interface("R2", "gi0/0/1")
        assert [str(a) for a in addresses.helper_addresses] == ["10.0.0.1"]
        session.execute("no ip helper-address")
        assert addresses.helper_addresses == []


class TestReasons:
    @pytest.mark.parametrize(
        ("r1", "r2", "client", "reason"),
        [
            ([], [], "PC-A", "R1 has no DHCP pool for the network of 192.168.10.1, "
             "and no ip helper-address on Gi0/0/1"),
            (POOL_2, [], "PC-C", "R2 has no DHCP pool for the network of 192.168.20.1, "
             "and no ip helper-address on Gi0/0/1"),
            (POOL_1, RELAY, "PC-C", "R1 has no DHCP pool for the network of 192.168.20.1"),
            (["ip dhcp pool EMPTY"], [], "PC-A",
             "R1 has no DHCP pool for the network of 192.168.10.1, "
             "and no ip helper-address on Gi0/0/1"),
            ([*POOL_1, "ip dhcp excluded-address 192.168.10.0 192.168.10.255"], [], "PC-A",
             "pool OFFICE1 on R1 has no free address"),
            ([*POOL_1, "int gi0/0/1", "shutdown"], [], "PC-A",
             "no router interface with an address hears PC-A; "
             "check the VLANs, the trunk and the router interface"),
            (["no ip route 192.168.20.0 255.255.255.0", *POOL_2], RELAY, "PC-C",
             "the helper address on R2 Gi0/0/1 gives no answer: R1 has no interface on the "
             "network of 192.168.20.1, and no route to it"),
            ([*POOL_1, "access-list 100 permit icmp any any", "int gi0/0/1",
              "ip access-group 100 in"], [], "PC-A",
             "access list 100 (in on R1 Gi0/0/1) stops traffic from 0.0.0.0 to "
             "255.255.255.255: no entry permits it"),
        ],
    )
    def test_named(
        self, state: NetworkState, r1: list[str], r2: list[str], client: str, reason: str
    ) -> None:
        _configure(state, "R1", *r1)
        _configure(state, "R2", *r2)
        assert _why(state, client) == reason
        assert _ask(state, client) == FAILED

    def test_an_access_list_can_let_requests_in(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1, "access-list 100 permit udp any any eq bootps",
                   "int gi0/0/1", "ip access-group 100 in")
        assert _why(state, "PC-A") is None

    def test_vlans_separate_clients_from_the_server(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        _configure(state, "SW1", "vlan 30", "int gi0/2", "switchport access vlan 30")
        assert _ask(state, "PC-A") == FAILED
        assert _ask(state, "PC-B") == "192.168.10.2"


class TestCommands:
    @pytest.mark.parametrize(
        ("command", "output"),
        [
            ("ip dhcp excluded-address 192.168.10.10 192.168.10.1",
             "% The first address must not be above the last one"),
            ("ip dhcp excluded-address 192.168.10.1 192.168.10",
             f"{INVALID}\n{' ' * 38}^"),
            ("no ip dhcp excluded-address 192.168.10.1",
             "% No matching excluded range to delete"),
            ("no ip dhcp pool NOPE", "% There is no DHCP pool NOPE"),
            ("network 192.168.10.0 0.0.0.255", f"{INVALID}\n{' ' * 21}^"),
            ("network 192.168.10.0 /31", f"{INVALID}\n{' ' * 21}^"),
            ("default-router", "% Incomplete command."),
            ("dns-server 1.1.1.1 bogus", f"{INVALID}\n{' ' * 19}^"),
        ],
    )
    def test_mistakes_change_nothing(
        self, state: NetworkState, command: str, output: str
    ) -> None:
        session = _configure(state, "R1", "ip dhcp pool OFFICE1")
        assert session.prompt() == "R1(dhcp-config)#"
        before = state.model_dump_json()
        assert session.execute(command).startswith(output)
        assert state.model_dump_json() == before
        assert session.prompt() == "R1(dhcp-config)#"

    def test_no_undoes_each_option(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1, "domain-name example.com", "no network",
                   "no default-router 192.168.10.1", "no dns-server", "no domain-name")
        pool = state.device("R1").dhcp_pools["OFFICE1"]  # type: ignore[attr-defined]
        assert pool.model_dump(exclude={"name"}) == {
            "network": None, "default_router": None, "dns_servers": (), "domain_name": None,
        }

    def test_bindings_shown_and_cleared(self, state: NetworkState) -> None:
        session = _configure(state, "R1", *POOL_1, "end")
        _ask(state, "PC-A")
        _ask(state, "PC-B")
        assert [line.split() for line in session.execute("sh ip dhcp bind").splitlines()] == [
            ["IP", "address", "Client", "Pool", "Type"],
            ["192.168.10.2", "PC-A", "OFFICE1", "Automatic"],
            ["192.168.10.3", "PC-B", "OFFICE1", "Automatic"],
        ]
        assert session.execute("clear ip dhcp binding 192.168.10.2") == ""
        assert list(_clients(state)) == ["PC-B"]
        assert session.execute("clear ip dhcp binding *") == ""
        assert _clients(state) == {}
        assert _host(state, "PC-A").uses_dhcp  # the client does not notice

    def test_deleting_a_pool_forgets_its_bindings(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        _ask(state, "PC-A")
        _configure(state, "R1", "no ip dhcp pool OFFICE1")
        assert _clients(state) == {}

    def test_the_gateway_belongs_to_dhcp(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        _ask(state, "PC-A")
        assert CliSession(state, "PC-A").execute("ip default-gateway 192.168.10.9") == (
            "% The gateway comes from DHCP; configure a static address first"
        )

    def test_ipconfig_with_a_static_address(self, state: NetworkState) -> None:
        session = CliSession(state, "PC-A")
        session.execute("ip address 192.168.10.5 255.255.255.0")
        output = session.execute("ipconfig")
        assert "manual configuration" in output and "192.168.10.5" in output


class TestConfiguration:
    def test_pasting_the_running_config_back(self, state: NetworkState) -> None:
        _configure(state, "R1", "ip dhcp excluded-address 192.168.10.1 192.168.10.10",
                   "ip dhcp excluded-address 192.168.20.1", *POOL_1,
                   "domain-name example.com", *POOL_2, "int gi0/0/1",
                   "ip helper-address 10.0.0.2")
        session = CliSession(state, "R1")
        config = session.execute("show running-config").split("!")[1].strip().splitlines()
        other = build_initial_state(LAB)
        _configure(other, "R1", *config)
        assert other.model_dump_json() == state.model_dump_json()

    def test_a_client_shows_dhcp_not_the_lease(self, state: NetworkState) -> None:
        _configure(state, "R1", *POOL_1)
        _ask(state, "PC-A")
        running = CliSession(state, "PC-A").execute("show running-config")
        assert " ip address dhcp" in running
        assert "192.168.10" not in running

    def test_saved_and_loaded(
        self, state: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(state, "R1", *POOL_1)
        _ask(state, "PC-A")
        save_session("lab", "R1", state)
        _snapshot, loaded = load_session("lab")
        assert loaded.model_dump_json() == state.model_dump_json()
        assert _ask(loaded, "PC-A") == "192.168.10.2"
