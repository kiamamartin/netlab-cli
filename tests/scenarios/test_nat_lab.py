"""ccna-nat-001: points for who is seen as what."""

from __future__ import annotations

import pytest
from tests.unit.test_nat import LAB, PAT, POOL, SIDES, STATIC, _configure
from tests.unit.test_scenario_loader import minimal_scenario_dict

from netlab.core.errors import ScenarioError
from netlab.grading import Assessment, grade
from netlab.scenarios import build_initial_state, parse_scenario
from netlab.scenarios.loader import validate_requirements

SHARED = ["access-list 1 permit 192.168.0.0 0.0.255.255", PAT[1]]


def _grade(*commands: str) -> Assessment:
    state = build_initial_state(LAB)
    _configure(state, *commands)
    return grade(LAB, state)


@pytest.mark.parametrize(
    ("commands", "points"),
    [
        ([], 10),  # the offices are connected already
        (SIDES, 10),
        ([*PAT, *POOL, *STATIC], 10),  # nothing marked inside or outside
        ([*SIDES, *PAT], 45),
        ([*SIDES, *POOL], 45),
        ([*SIDES, *STATIC], 30),
        ([*SIDES, *SHARED, *STATIC], 90),  # office B online, but not by the pool
        ([*SIDES, *PAT, *POOL, *STATIC], 100),
    ],
)
def test_points(commands: list[str], points: int) -> None:
    result = _grade(*commands)
    assert result.earned_points == points
    assert all(check.detail for check in result.failed_checks)


def test_telling_the_provider_the_private_networks_is_not_enough() -> None:
    state = build_initial_state(LAB)
    _configure(state, "ip route 192.168.0.0 255.255.0.0 203.0.113.2", device="ISP")
    assert grade(LAB, state).earned_points == 40


@pytest.mark.parametrize("kind", ["nat_source", "nat_published"])
def test_unknown_devices_are_reported(kind: str) -> None:
    data = minimal_scenario_dict()
    address = {"first_address": "1.1.1.1"} if kind == "nat_source" else {"address": "1.1.1.1"}
    data["requirements"] = [
        {"id": "r", "category": "c", "points": 100, "type": kind,
         "source": "NOPE", "destination": "SW1", **address}
    ]
    assert "NOPE" in "; ".join(validate_requirements(parse_scenario(data)))


def test_a_reversed_range_is_refused() -> None:
    data = minimal_scenario_dict()
    data["requirements"] = [
        {"id": "r", "category": "c", "points": 100, "type": "nat_source", "source": "SW1",
         "destination": "SW1", "first_address": "1.1.1.9", "last_address": "1.1.1.1"}
    ]
    with pytest.raises(ScenarioError, match="below first_address"):
        parse_scenario(data)
