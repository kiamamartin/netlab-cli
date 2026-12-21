"""ccna-ssh-001: SSH instead of telnet, an access-class, and the passwords of a switch."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "security" / "ccna-ssh-001.yaml"
)

SSH = ["ip domain-name lab.local", "crypto key generate rsa modulus 1024", "ip ssh version 2",
       "username admin privilege 15 secret Adm1n!",
       "line vty 0 4", "login local", "transport input ssh", "exit"]
ONLY_ADMIN = ["access-list 10 permit host 10.0.99.100", "line vty 0 4", "access-class 10 in",
              "exit"]
SECRETS = ["enable secret Cl4ss!", "line con 0", "password C0ns0le", "login", "exit",
           "service password-encryption"]
COMPLETE = SSH + ONLY_ADMIN + SECRETS


def _after(**commands: list[str]) -> Assessment:
    state = build_initial_state(LAB)
    for device, lines in commands.items():
        session = CliSession(state, device)
        for line in ["enable", "conf t", *lines]:
            output = session.execute(line)
            assert line.startswith("crypto") or output == "", (line, output)
    return grade(LAB, state)


def _lost(assessment: Assessment) -> set[str]:
    return {r.requirement_id for r in assessment.results if r.points_earned < r.points_possible}


def test_untouched_scores_nothing() -> None:
    assert _after().earned_points == 0


def test_starts_reachable() -> None:
    state = build_initial_state(LAB)
    for address in ("10.0.99.11", "10.0.99.12"):
        assert "!!!!!" in CliSession(state, "PC-ADMIN").execute(f"ping {address}")


def test_complete_scores_in_full() -> None:
    assert _after(SW1=COMPLETE, SW2=COMPLETE).percentage == 100


def test_each_switch_is_half() -> None:
    assert _after(SW1=COMPLETE).earned_points == 50


def test_ssh_alone() -> None:
    assert _lost(_after(SW1=SSH, SW2=SSH)) == {
        f"{switch}-{part}" for switch in ("sw1", "sw2")
        for part in ("only-admin", "enable-secret", "console", "encryption")
    }


def test_the_access_list_must_let_the_admin_in() -> None:
    sw1 = [*COMPLETE, "no access-list 10", "access-list 10 permit host 10.0.99.50"]
    assert _lost(_after(SW1=sw1, SW2=COMPLETE)) == {"sw1-ssh", "sw1-only-admin"}


def test_pc_a_still_reaches_the_switches() -> None:
    state = build_initial_state(LAB)
    assert "!!!!!" in CliSession(state, "PC-A").execute("ping 10.0.99.11")


@pytest.mark.parametrize(
    ("change", "lost"),
    [
        ("transport input telnet ssh", {"sw1-no-telnet"}),
        ("login", {"sw1-ssh"}),  # a line password: SSH needs users
        ("transport input telnet", {"sw1-ssh", "sw1-no-telnet"}),
    ],
)
def test_vty_mistakes(change: str, lost: set[str]) -> None:
    sw1 = [*COMPLETE, "line vty 0 4", change]
    assert _lost(_after(SW1=sw1, SW2=COMPLETE)) == lost


def test_cutting_the_switch_off_earns_no_refusal_points() -> None:
    sw1 = [*COMPLETE, "interface vlan 99", "shutdown"]
    assert _lost(_after(SW1=sw1, SW2=COMPLETE)) == {"sw1-ssh", "sw1-no-telnet", "sw1-only-admin"}


def test_plain_enable_password_is_not_a_secret() -> None:
    sw1 = [line if line != "enable secret Cl4ss!" else "enable password Cl4ss!"
           for line in COMPLETE]
    assert _lost(_after(SW1=sw1, SW2=COMPLETE)) == {"sw1-enable-secret"}
