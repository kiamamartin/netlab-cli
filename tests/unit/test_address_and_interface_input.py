"""Addresses a real device refuses, and interface names typed with a space."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file

SCENARIO = Path(__file__).parents[2] / "scenarios" / "vlan" / "ccna-vlan-001.yaml"
MARKER = "% Invalid input detected at '^' marker."


def _session(hostname: str, *commands: str) -> CliSession:
    session = CliSession(build_initial_state(load_scenario_file(SCENARIO)), hostname)
    for command in ("enable", "configure terminal", *commands):
        assert session.execute(command) == ""
    return session


@pytest.fixture(params=["R1", "PC-A"])
def addressed(request: pytest.FixtureRequest) -> tuple[CliSession, str]:
    """A session ready for ``ip address``, on a router port and on a PC."""
    if request.param == "R1":
        return _session("R1", "interface gi0/0/0"), "GigabitEthernet0/0/0"
    return _session("PC-A", "end"), "Ethernet0"


class TestAddresses:
    @pytest.mark.parametrize(
        ("argument", "expected"),
        [
            ("192.168.1.0 255.255.255.0",
             "% Bad mask /24 for address 192.168.1.0: that is the network address."),
            ("192.168.1.255 /24",
             "% Bad mask /24 for address 192.168.1.255: that is the broadcast address."),
            ("10.0.0.4 255.255.255.252",
             "% Bad mask /30 for address 10.0.0.4: that is the network address."),
            ("224.0.0.1 255.255.255.0", "% Not a valid host address - 224.0.0.1"),
            ("255.255.255.255 /32", "% Not a valid host address - 255.255.255.255"),
            ("127.0.0.1 255.0.0.0", "% Not a valid host address - 127.0.0.1"),
            ("0.0.0.0 255.255.255.0", "% Not a valid host address - 0.0.0.0"),
        ],
    )
    def test_unusable_addresses_say_why(
        self, addressed: tuple[CliSession, str], argument: str, expected: str
    ) -> None:
        session, name = addressed
        session.execute("ip address 10.9.9.9 255.255.255.0")
        assert session.execute(f"ip address {argument}") == expected
        assert session.device.get_interface(name).cidr == "10.9.9.9/24"

    @pytest.mark.parametrize(
        "mask", ["0.0.0.255", "0.0.0.0", "/0", "255.0.255.0", "/33", "24", "bogus"]
    )
    def test_bad_masks_are_marked(
        self, addressed: tuple[CliSession, str], mask: str
    ) -> None:
        session, name = addressed
        line = f"ip address 10.0.0.1 {mask}"
        assert session.execute(line) == f"{MARKER}\n{' ' * line.index(mask, 20)}^"
        assert not session.device.get_interface(name).has_ip

    def test_bad_address_is_marked(self, addressed: tuple[CliSession, str]) -> None:
        session, _name = addressed
        output = session.execute("ip address 10.0.0.999 255.255.255.0")
        assert output == f"{MARKER}\n{' ' * 11}^"

    @pytest.mark.parametrize(
        ("argument", "cidr"),
        [
            ("10.0.0.5 255.255.255.252", "10.0.0.5/30"),
            ("10.0.0.0 255.255.255.254", "10.0.0.0/31"),
            ("10.0.0.1 /31", "10.0.0.1/31"),
            ("10.0.0.1 255.255.255.255", "10.0.0.1/32"),
            ("10.1.0.0 255.0.0.0", "10.1.0.0/8"),
        ],
    )
    def test_usable_addresses_are_kept(
        self, addressed: tuple[CliSession, str], argument: str, cidr: str
    ) -> None:
        session, name = addressed
        assert session.execute(f"ip address {argument}") == ""
        assert session.device.get_interface(name).cidr == cidr


class TestInterfaceNames:
    @pytest.mark.parametrize(
        ("hostname", "command", "name"),
        [
            ("SW1", "interface gi 0/1", "GigabitEthernet0/1"),
            ("SW1", "int GigabitEthernet 0/2", "GigabitEthernet0/2"),
            ("SW1", "interface vlan 10", "Vlan10"),
            ("R1", "interface g 0/0/0.10", "GigabitEthernet0/0/0.10"),
        ],
    )
    def test_space_before_the_number(self, hostname: str, command: str, name: str) -> None:
        session = _session(hostname, command)
        assert session.context == name

    def test_works_from_another_interface(self) -> None:
        session = _session("SW1", "interface gi 0/1", "interface gi 0/2")
        assert session.context == "GigabitEthernet0/2"

    @pytest.mark.parametrize(
        ("command", "caret"),
        [
            ("interface gi0/1 0", 16),  # must not become gi0/10
            ("interface gi 0/x", 13),
            ("interface gizmo 0/1", 10),
            ("interface gi 0/1 extra", 17),
        ],
    )
    def test_mistakes_are_marked(self, command: str, caret: int) -> None:
        session = _session("SW1")
        assert session.execute(command) == f"{MARKER}\n{' ' * caret}^"
        assert set(session.device.interfaces) == {
            "GigabitEthernet0/1", "GigabitEthernet0/2", "GigabitEthernet0/3"
        }

    def test_type_alone_is_incomplete(self) -> None:
        output = _session("SW1").execute("interface gi")
        assert output.startswith("% Incomplete command.")
