"""ccna-acl-001: any list that enforces the rules is right, half rules earn half."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_scenario_loader import minimal_scenario_dict

from netlab.core.errors import ScenarioError
from netlab.grading import Assessment, grade
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file, parse_scenario
from netlab.scenarios.loader import validate_requirements

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "security" / "ccna-acl-001.yaml"
)
WEB = "access-list 100 permit tcp 192.168.20.0 0.0.0.255 host 192.168.30.10 eq 80"
NO_SERVER = "access-list 100 deny ip 192.168.20.0 0.0.0.255 host 192.168.30.10"
NO_ADMIN = "access-list 100 deny ip 192.168.20.0 0.0.0.255 192.168.10.0 0.0.0.255"
REST = "access-list 100 permit ip any any"
APPLY = ["interface gi0/0/1", "ip access-group 100 in"]


def _grade(*commands: str) -> Assessment:
    state = build_initial_state(LAB)
    session = CliSession(state, "R1")
    for command in ("enable", "conf t", *commands):
        assert session.execute(command) == "", command
    return grade(LAB, state)


@pytest.mark.parametrize(
    ("commands", "points"),
    [
        ([], 20),
        ([WEB, NO_SERVER, NO_ADMIN, REST, *APPLY], 100),
        ([WEB, NO_SERVER, NO_ADMIN, REST], 20),  # never applied
        ([WEB, NO_SERVER, NO_ADMIN, *APPLY], 90),  # the implicit deny cuts off INET
        ([NO_SERVER, WEB, NO_ADMIN, REST, *APPLY], 75),  # wrong order: no web page
        ([REST, WEB, NO_SERVER, NO_ADMIN, *APPLY], 20),  # wrong order: nothing stopped
        # Applied outbound it sees only traffic towards the guests.
        ([WEB, NO_SERVER, NO_ADMIN, REST, "interface gi0/0/1", "ip access-group 100 out"], 20),
        # Two lists near the destinations do the job as well.
        ([WEB, NO_SERVER, REST, "interface gi0/0/2", "ip access-group 100 out",
          "access-list 10 deny 192.168.20.0 0.0.0.255", "access-list 10 permit any",
          "interface gi0/0/0", "ip access-group 10 out"], 100),
        # Pulling the plug is not an access policy.
        (["interface gi0/0/1", "shutdown"], 10),
    ],
)
def test_points(commands: list[str], points: int) -> None:
    assert _grade(*commands).earned_points == points


def test_report_says_what_got_through() -> None:
    results = {r.requirement_id: r for r in _grade(NO_SERVER, REST, *APPLY).results}
    web = results["guests-only-web"]
    assert web.expected == (
        "ping, TCP port 22, TCP port 443 stopped by an access list; TCP port 80 allowed"
    )
    assert web.actual == "TCP port 80 does not get through"
    assert "entry 10 denies it" in web.detail
    assert results["guests-not-in-admin"].actual == "ping, TCP port 22 gets through"


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"deny": []}, "deny"),
        ({"deny": ["tcp"]}, "must be icmp, tcp/<port> or udp/<port>"),
        ({"deny": ["tcp/0"]}, "must be icmp"),
        ({"deny": ["icmp"], "source": "PC-A", "destination": "SW1"}, "needs a pc or server"),
        ({"deny": ["icmp"], "source": "PC-Z"}, "unknown device"),
    ],
)
def test_author_mistakes(fields: dict, problem: str) -> None:
    data = minimal_scenario_dict()
    data["topology"]["devices"].append(
        {"name": "PC-A", "type": "pc", "interfaces": [{"name": "Ethernet0"}]}
    )
    data["requirements"] = [{
        "id": "r", "category": "c", "points": 100, "type": "access_policy",
        "source": "SW1", "destination": "PC-A", **fields,
    }]
    with pytest.raises(ScenarioError, match=problem):
        scenario = parse_scenario(data)
        raise ScenarioError("; ".join(validate_requirements(scenario)))
