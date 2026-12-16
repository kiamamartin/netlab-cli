"""Every value a lab grades can be read in its objectives, not only in the hints."""

from __future__ import annotations

import re
from ipaddress import IPv4Network
from pathlib import Path

import pytest

from netlab.scenarios import discover_scenarios
from netlab.scenarios.schema import Difficulty, Scenario

LABS = [lab for _path, lab in discover_scenarios(Path(__file__).parents[2] / "scenarios")[0]]
# Working these values out is the exercise.
WORKED_OUT = {"ccna-subnet-001"}


def _given(lab: Scenario) -> list[str]:
    """Addresses, masks, gateways and VLAN names the lab checks."""
    values = []
    for requirement in lab.requirements:
        fields = requirement.model_dump()
        if fields.get("address") is not None and fields.get("prefix") is not None:
            values.append(f"{fields['address']}/{fields['prefix']}")
        if fields.get("gateway") is not None and requirement.type == "host_gateway":
            values.append(str(fields["gateway"]))
        if fields.get("name") is not None:
            values.append(fields["name"])
    return values


@pytest.mark.parametrize("lab", LABS, ids=lambda lab: lab.id)
def test_objectives_state_what_is_graded(lab: Scenario) -> None:
    if lab.id in WORKED_OUT or lab.difficulty is Difficulty.TROUBLESHOOTING:
        pytest.skip("finding these is the exercise, or they are configured already")
    text = " ".join(lab.objectives)
    missing = []
    for value in _given(lab):
        address, _, prefix = value.partition("/")
        if not prefix:
            found = value in text
        else:
            mask = str(IPv4Network(value, strict=False).netmask)
            network = str(IPv4Network(value, strict=False))
            host = "." + address.rsplit(".", 1)[1]
            found = (
                value in text
                or (address in text and (mask in text or f"/{prefix}" in text))
                # "10.1.10.0/24, with R1 as .1"
                or (network in text and re.search(rf"(?<![\d.]){re.escape(host)}(?!\d)", text))
            )
        if not found:
            missing.append(value)
    assert not missing, f"{lab.id} grades {missing} without saying so"
