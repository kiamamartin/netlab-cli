"""HSRP: standby commands, the election, the virtual address and show standby."""

from __future__ import annotations

from ipaddress import IPv4Address
from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.network import hsrp
from netlab.network.reachability import why_unreachable
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "routing" / "ccna-hsrp-001.yaml"
)
VIP = "192.168.10.254"
R1 = ["int g0/0/0", f"standby 10 ip {VIP}", "standby 10 priority 110", "standby 10 preempt"]
R2 = ["int g0/0/0", f"standby 10 ip {VIP}", "standby 10 preempt"]


@pytest.fixture()
def lab() -> NetworkState:
    return build_initial_state(LAB)


def _run(state: NetworkState, device: str, *commands: str) -> list[str]:
    session = CliSession(state, device)
    return [session.execute(command) for command in ("enable", "conf t", *commands)][2:]


def _configure(state: NetworkState, device: str, *commands: str) -> None:
    outputs = _run(state, device, *commands)
    assert outputs == [""] * len(commands), outputs


def _role(state: NetworkState, device: str, group: int = 10) -> str:
    router = state.device(device)
    return hsrp.role(state, router, router.get_interface("Gi0/0/0"), group)  # type: ignore[arg-type]


class TestCommands:
    @pytest.mark.parametrize(
        ("command", "error"),
        [
            ("standby 10 ip 10.9.9.9", "% Address 10.9.9.9 in group 10 not within a subnet"),
            ("standby 10 ip 192.168.10.1", "% Address 192.168.10.1 in group 10 is the address"),
            ("standby 10 priority 300", "% Invalid input"),
            ("standby 256 ip 192.168.10.254", "% Invalid input"),
            ("standby 10", "% Incomplete command"),
            ("standby 10 preempt now", "% Invalid input"),
        ],
    )
    def test_mistakes(self, lab: NetworkState, command: str, error: str) -> None:
        output = _run(lab, "R1", "int g0/0/0", command)[1]
        assert output.startswith(error), output
        assert lab.device("R1").get_interface("Gi0/0/0").standby == {}

    def test_running_config_and_removal(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1, f"standby ip {VIP}")
        config = CliSession(lab, "R1").execute("show running-config").splitlines()
        start = config.index(" ip address 192.168.10.1 255.255.255.0") + 1
        assert config[start : start + 4] == [
            f" standby ip {VIP}",  # group 0 is written without its number
            f" standby 10 ip {VIP}", " standby 10 priority 110", " standby 10 preempt",
        ]
        _configure(lab, "R1", "int g0/0/0", "no standby 10 preempt", "no standby 10 priority",
                   "no standby 0")
        interface = lab.device("R1").get_interface("Gi0/0/0")
        assert list(interface.standby) == [10]
        assert interface.standby[10].priority == 100 and not interface.standby[10].preempt

    def test_show_standby_brief(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", *R2)
        lines = CliSession(lab, "R2").execute("show standby brief").splitlines()
        assert lines[-1].split() == ["Gi0/0/0", "10", "100", "P", "Standby", "192.168.10.1",
                                     "local", VIP]

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _configure(lab, "R1", *R1)
        save_session("lab", "R1", lab, 1)
        restored = load_session("lab")[1]
        assert restored.device("R1").get_interface("Gi0/0/0").standby == (
            lab.device("R1").get_interface("Gi0/0/0").standby
        )


class TestElection:
    def test_priority_then_address(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1[:2])
        _configure(lab, "R2", *R2[:2])
        assert (_role(lab, "R1"), _role(lab, "R2")) == ("Standby", "Active")  # .2 beats .1
        _configure(lab, "R1", "int g0/0/0", "standby 10 priority 101")
        assert (_role(lab, "R1"), _role(lab, "R2")) == ("Active", "Standby")

    def test_the_virtual_address_is_learned(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", "int g0/0/0", "standby 10 priority 90")
        router = lab.device("R2")
        port = router.get_interface("Gi0/0/0")
        assert hsrp.virtual_ip(lab, router, port, 10) == IPv4Address(VIP)  # type: ignore[arg-type]
        assert _role(lab, "R2") == "Standby"

    def test_failover(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", *R2)
        _configure(lab, "R1", "int g0/0/0", "shutdown")
        assert (_role(lab, "R1"), _role(lab, "R2")) == ("Init", "Active")
        assert "!!!!!" in CliSession(lab, "PC-A").execute("ping 10.0.30.100")
        assert "!!!!!" in CliSession(lab, "PC-A").execute(f"ping {VIP}")

    def test_different_groups_are_two_gateways_on_one_address(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1)
        _configure(lab, "R2", "int g0/0/0", f"standby 20 ip {VIP}")
        assert (_role(lab, "R1"), _role(lab, "R2", 20)) == ("Active", "Active")
        assert why_unreachable(lab, "PC-A", "SRV1") == f"more than one device has the address {VIP}"

    def test_no_gateway_explains_why(self, lab: NetworkState) -> None:
        _configure(lab, "R1", *R1, "no ip address")
        assert why_unreachable(lab, "PC-A", "SRV1") == (
            f"R1 Gi0/0/0 has standby 10 ip {VIP}, the default gateway of PC-A, "
            "but no address of its own: HSRP needs one"
        )
