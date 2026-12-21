"""Troubleshooting labs: broken as promised, fair to solve, no free points."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.unit.test_scenario_loader import minimal_scenario_dict
from typer.testing import CliRunner

from netlab.cli.app import app
from netlab.core.errors import ScenarioError
from netlab.grading import Assessment, grade, render_assessment
from netlab.ios.machine import CliSession
from netlab.network.state import NetworkState
from netlab.scenarios import (
    build_initial_state,
    discover_scenarios,
    load_scenario_file,
    parse_scenario,
)
from netlab.scenarios.schema import Scenario

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
LABS = {
    scenario.id: scenario
    for _path, scenario in discover_scenarios(SCENARIOS_DIR)[0]
    if scenario.difficulty.value == "troubleshooting"
}
ONE, THREE, ROUTES = "ccna-tshoot-001", "ccna-tshoot-002", "ccna-tshoot-003"
OFFICE, BRANCH, WEEKEND = "ccna-tshoot-004", "ccna-tshoot-005", "ccna-tshoot-006"

Repair = tuple[str, list[str]]
TRUNK: Repair = ("SW1", ["interface gi0/1", "switchport trunk allowed vlan add 20"])
GATEWAY: Repair = ("PC-A", ["ip default-gateway 192.168.10.1"])
TAG: Repair = ("R1", ["interface gi0/0/0.20", "encapsulation dot1q 20"])
PORT: Repair = ("SW1", ["interface gi0/4", "no shutdown"])
NEXT_HOP: Repair = ("R1", ["no ip route 192.168.30.0 255.255.255.0",
                           "ip route 192.168.30.0 255.255.255.0 10.0.12.2"])
NETWORK: Repair = ("R1", ["no ip route 192.168.2.0 255.255.255.0",
                          "ip route 192.168.20.0 255.255.255.0 10.0.12.2"])
WAY_BACK: Repair = ("R3", ["ip route 192.168.20.0 255.255.255.0 10.0.23.1"])
EXCLUDED: Repair = ("R1", ["no ip dhcp excluded-address 192.168.10.1 192.168.10.254",
                           "ip dhcp excluded-address 192.168.10.1 192.168.10.10"])
WILDCARD: Repair = ("R1", ["ip access-list extended SERVERS", "no 20",
                           "permit ip 192.168.10.0 0.0.0.255 host 192.168.30.10"])
REQUESTS: Repair = ("R1", ["ip access-list extended GUESTS", "permit udp any any eq bootps"])
ROUTER: Repair = ("R1", ["ip dhcp pool GUEST", "default-router 192.168.20.1"])
RENEW: list[Repair] = [("PC-A", ["ip address dhcp"]), ("PC-B", ["ip address dhcp"])]
PASSIVE: Repair = ("R3", ["router ospf 1", "no passive-interface gi0/0/0",
                          "passive-interface gi0/0/1"])
DEFAULT: Repair = ("R1", ["router ospf 1", "default-information originate"])
NAT_LIST: Repair = ("R1", ["ip access-list standard OFFICES", "permit 192.168.20.0 0.0.0.255",
                           "permit 192.168.30.0 0.0.0.255"])
STATIC: Repair = ("R1", ["no ip nat inside source static 192.168.40.11 203.0.113.10",
                         "ip nat inside source static 192.168.40.10 203.0.113.10"])
OLD_PC: Repair = ("SW2", ["interface gi0/4",
                         "no switchport port-security mac-address sticky 0211.2233.4455"])
GUARD: Repair = ("SW3", ["interface gi0/2", "no spanning-tree bpduguard"])
BUNDLE: Repair = ("SW1", ["interface range gi0/1 - 2", "channel-group 1 mode active"])
ROOT: Repair = ("SW3", ["no spanning-tree vlan 10 priority"])
REPAIRS = {
    ONE: [TRUNK],
    THREE: [GATEWAY, TAG, PORT],
    ROUTES: [NEXT_HOP, NETWORK, WAY_BACK],
    OFFICE: [EXCLUDED, WILDCARD, REQUESTS, ROUTER, *RENEW],
    BRANCH: [PASSIVE, DEFAULT, NAT_LIST, STATIC],
    WEEKEND: [OLD_PC, GUARD, BUNDLE, ROOT],
}


def _after(lab: Scenario, *repairs: Repair) -> tuple[NetworkState, Assessment]:
    state = build_initial_state(lab)
    for hostname, commands in repairs:
        session = CliSession(state, hostname)
        enter = ("enable",) if hostname.startswith(("PC", "SRV")) else ("enable", "conf t")
        for command in (*enter, *commands):
            output = session.execute(command)
            assert command == "ip address dhcp" or output == "", command
    return state, grade(lab, state)


def test_every_lab_here_is_covered() -> None:
    assert set(LABS) == set(REPAIRS)


@pytest.mark.parametrize("lab_id", REPAIRS)
class TestEveryLab:
    def test_untouched_scores_only_for_keeping_the_design(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id])
        assert assessment.earned_points == 15
        assert {r.category for r in assessment.passed_checks} == {"Design Kept"}

    def test_repaired_scores_in_full(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id], *REPAIRS[lab_id])
        assert assessment.percentage == 100

    def test_hints_give_every_lost_point_a_cause(self, lab_id: str) -> None:
        _state, assessment = _after(LABS[lab_id])
        assert all(result.detail for result in assessment.failed_checks)


@pytest.mark.parametrize("lab_id", [ONE, THREE, ROUTES])  # the others: see below
def test_default_report_tells_the_symptom_not_the_cause(lab_id: str) -> None:
    _state, assessment = _after(LABS[lab_id])
    failed = render_assessment(assessment).split("FAILED")[1].split("By category")[0]
    assert "no reply" in failed
    assert not re.search(r"Gi|VLAN|allowed|shut|gateway|tagged|route|next hop", failed)


def test_one_fault_is_named_by_its_hint() -> None:
    _state, assessment = _after(LABS[ONE])
    hints = {r.detail for r in assessment.failed_checks}
    assert hints == {"VLAN 20 is not allowed on SW1 Gi0/1"}


def test_three_faults_have_three_different_hints() -> None:
    _state, assessment = _after(LABS[THREE])
    hints = {r.requirement_id: r.detail for r in assessment.failed_checks}
    assert hints["pc-a-reaches-srv1"] == (
        "no device has the address 192.168.10.254, the default gateway of PC-A"
    )
    assert hints["pc-b-reaches-srv1"] == (
        "R1 Gi0/0/0.20 expects traffic tagged with VLAN 200, "
        "but it arrives tagged with VLAN 20"
    )
    assert hints["pc-c-reaches-srv1"] == "SW1 Gi0/4 is shut down"


@pytest.mark.parametrize(
    ("repair", "solved"),
    [(GATEWAY, "pc-a-reaches-srv1"), (TAG, "pc-b-reaches-srv1"), (PORT, "pc-c-reaches-srv1")],
)
def test_each_repair_earns_its_points_alone(repair: Repair, solved: str) -> None:
    _state, assessment = _after(LABS[THREE], repair)
    assert assessment.earned_points == 40
    assert solved in {r.requirement_id for r in assessment.passed_checks}


def test_routing_faults_have_three_different_hints() -> None:
    _state, assessment = _after(LABS[ROUTES])
    assert {r.requirement_id: r.detail for r in assessment.failed_checks} == {
        "pc-a-reaches-srv1": "the route on R1 to 192.168.30.0/24 is not used: "
        "R1 cannot reach its next hop, 10.0.23.2",
        "pc-b-reaches-srv1": "SRV1 cannot reply: R3 has no interface on the network of "
        "192.168.20.10, and no route to it",
        "pc-a-reaches-pc-b": "R1 has no interface on the network of 192.168.20.10, "
        "and no route to it",
    }


@pytest.mark.parametrize(
    ("repair", "solved", "points"),
    [(NEXT_HOP, "pc-a-reaches-srv1", 45), (WAY_BACK, "pc-b-reaches-srv1", 45),
     (NETWORK, "pc-a-reaches-pc-b", 40)],
)
def test_each_routing_repair_earns_its_points_alone(
    repair: Repair, solved: str, points: int
) -> None:
    _state, assessment = _after(LABS[ROUTES], repair)
    assert assessment.earned_points == points
    assert solved in {r.requirement_id for r in assessment.passed_checks}


def test_default_routes_are_a_fair_repair() -> None:
    """The tickets ask for a working network, not for particular routes."""
    _state, assessment = _after(
        LABS[ROUTES],
        ("R1", ["no ip route 192.168.30.0 255.255.255.0", "ip route 0.0.0.0 0.0.0.0 10.0.12.2"]),
        ("R3", ["ip route 0.0.0.0 0.0.0.0 10.0.23.1"]),
    )
    assert assessment.percentage == 100


class TestMondayMorning:
    """ccna-tshoot-004: DHCP and access list faults that hide one another."""

    def test_report_tells_symptoms(self) -> None:
        _state, assessment = _after(LABS[OFFICE], *RENEW)
        failed = render_assessment(assessment).split("FAILED")[1].split("By category")[0]
        assert "no address" in failed and "no reply" in failed
        assert not re.search(r"GUESTS|SERVERS|STAFF|pool|bootps|excluded|\.254, gateway .*\.254",
                             failed)

    def test_hints_name_the_three_visible_faults(self) -> None:
        _state, assessment = _after(LABS[OFFICE], *RENEW)
        hints = {r.requirement_id: r.detail for r in assessment.failed_checks}
        assert hints["pc-a-lease"] == "pool STAFF on R1 has no free address"
        assert hints["pc-c-reaches-srv1"].startswith("access list SERVERS (out on R1 Gi0/0/2)")
        assert hints["pc-b-lease"].startswith("access list GUESTS (in on R1 Gi0/0/1)")

    @pytest.mark.parametrize(
        ("repairs", "points"),
        [
            ([EXCLUDED], 35),
            ([WILDCARD], 35),
            ([REQUESTS], 25),  # half a lease: the fourth fault shows up
            ([ROUTER], 15),
            ([REQUESTS, ROUTER], 60),
            ([EXCLUDED, WILDCARD, REQUESTS], 65),
        ],
    )
    def test_points_per_repair(self, repairs: list[Repair], points: int) -> None:
        _state, assessment = _after(LABS[OFFICE], *repairs, *RENEW)
        assert assessment.earned_points == points

    def test_the_fourth_fault_appears_after_the_third(self) -> None:
        _state, assessment = _after(LABS[OFFICE], REQUESTS, *RENEW)
        lease = next(r for r in assessment.results if r.requirement_id == "pc-b-lease")
        assert lease.actual == "gateway 192.168.20.254"

    def test_repairing_without_renewing_is_not_enough(self) -> None:
        _state, assessment = _after(LABS[OFFICE], EXCLUDED, WILDCARD, REQUESTS, ROUTER)
        assert assessment.earned_points == 35

    @pytest.mark.parametrize(
        ("name", "points"), [("GUESTS", 90), ("SERVERS", 95)]
    )
    def test_dropping_an_access_list_costs_points(self, name: str, points: int) -> None:
        drop: Repair = ("R1", [f"no ip access-list extended {name}"])
        _state, assessment = _after(
            LABS[OFFICE], EXCLUDED, WILDCARD, REQUESTS, ROUTER, drop, *RENEW
        )
        assert assessment.earned_points == points

    def test_addresses_typed_by_hand_are_not_full_marks(self) -> None:
        by_hand: Repair = ("PC-A", ["ip address 192.168.10.11 255.255.255.0",
                                    "ip default-gateway 192.168.10.1"])
        _state, assessment = _after(
            LABS[OFFICE], WILDCARD, REQUESTS, ROUTER, RENEW[1], by_hand
        )
        assert assessment.earned_points == 80


class TestNewBranch:
    """ccna-tshoot-005: OSPF and NAT faults, one behind another."""

    def test_report_tells_symptoms(self) -> None:
        _state, assessment = _after(LABS[BRANCH])
        failed = render_assessment(assessment).split("FAILED")[1].split("By category")[0]
        assert "no reply" in failed
        assert not re.search(r"Gi|passive|neighbour|originate|OFFICES|access list|\.40\.11", failed)

    def test_hints_name_the_three_visible_faults(self) -> None:
        _state, assessment = _after(LABS[BRANCH])
        hints = {r.requirement_id: r.detail or "" for r in assessment.failed_checks}
        assert hints["pc-c-reaches-srv1"].endswith(
            "R3 and R2 are not OSPF neighbours: R3 Gi0/0/0 is a passive interface"
        )
        for requirement in ("pc-b-reaches-inet", "r2-default"):
            assert hints[requirement].endswith(
                "R1 has a default route, but does not pass it on by OSPF "
                "(default-information originate)"
            )
        assert hints["srv1-published"] == "no device has the address 192.168.40.11"

    def test_the_fourth_fault_appears_after_the_default_route(self) -> None:
        _state, assessment = _after(LABS[BRANCH], DEFAULT)
        hints = {r.requirement_id: r.detail or "" for r in assessment.failed_checks}
        reason = "access list OFFICES on R1 does not permit 192.168.20.10"
        assert hints["pc-b-address"] == reason
        assert reason in hints["pc-b-reaches-inet"]
        assert "OSPF" not in hints["pc-b-reaches-inet"]  # the provider is not to blame

    @pytest.mark.parametrize(
        ("repairs", "points"),
        [
            ([PASSIVE], 35),
            ([DEFAULT], 20),
            ([NAT_LIST], 15),
            ([STATIC], 35),
            ([DEFAULT, NAT_LIST], 40),
            ([PASSIVE, DEFAULT, STATIC], 65),
            ([PASSIVE, DEFAULT, NAT_LIST], 80),
        ],
    )
    def test_points_per_repair(self, repairs: list[Repair], points: int) -> None:
        _state, assessment = _after(LABS[BRANCH], *repairs)
        assert assessment.earned_points == points

    @pytest.mark.parametrize(
        ("repairs", "lost"),
        [
            # Static routes around the broken OSPF.
            ([NAT_LIST, STATIC,
              ("R1", ["ip route 192.168.30.0 255.255.255.0 10.0.12.2"]),
              ("R2", ["ip route 0.0.0.0 0.0.0.0 10.0.12.1",
                      "ip route 192.168.30.0 255.255.255.0 10.0.23.2"]),
              ("R3", ["ip route 0.0.0.0 0.0.0.0 10.0.23.1"])],
             {"r2-default", "r3-default"}),
            # Teaching the provider the private networks.
            ([PASSIVE, DEFAULT, STATIC,
              ("ISP", ["ip route 192.168.0.0 255.255.0.0 203.0.113.2"])],
             {"pc-b-address", "pc-c-address"}),
        ],
    )
    def test_ways_around_the_design_cost_points(
        self, repairs: list[Repair], lost: set[str]
    ) -> None:
        _state, assessment = _after(LABS[BRANCH], *repairs)
        assert {r.requirement_id for r in assessment.failed_checks} == lost


class TestWeekend:
    """ccna-tshoot-006: spanning tree, EtherChannel and port security."""

    def test_report_tells_symptoms(self) -> None:
        _state, assessment = _after(LABS[WEEKEND])
        report = render_assessment(assessment)
        assert not re.search(r"BPDU guard took|passive|active|priority|SW2 Gi|Gi0/4 down", report)

    def test_every_fault_has_its_own_hint(self) -> None:
        state, assessment = _after(LABS[WEEKEND])
        hints = {r.requirement_id: r.detail or "" for r in assessment.failed_checks}
        address = state.device("PC-A").mac_address("Ethernet0")
        assert hints["pc-a-reaches-srv1"] == (
            f"port security took SW2 Gi0/4 down: it does not allow the address {address}"
        )
        # Not the cable that the check itself pulls out.
        assert hints["pc-c-survives"] == (
            "BPDU guard took SW3 Gi0/2 down: there is a switch behind it"
        )
        assert "modes at both ends" in hints["one-link"]
        assert hints["sw1-root"] == (
            "SW3 has a very low priority. Configure there: no spanning-tree vlan 10 priority"
        )

    @pytest.mark.parametrize(
        ("repair", "points"), [(OLD_PC, 40), (GUARD, 35), (BUNDLE, 35), (ROOT, 35)]
    )
    def test_each_repair_earns_its_points_alone(self, repair: Repair, points: int) -> None:
        _state, assessment = _after(LABS[WEEKEND], repair)
        assert assessment.earned_points == points

    @pytest.mark.parametrize(
        "repairs",
        [
            [GUARD, BUNDLE, OLD_PC, ("SW1", ["spanning-tree vlan 10 priority 0"])],
            [GUARD, ROOT, OLD_PC, ("SW2", ["int range gi0/1 - 2", "channel-group 1 mode active"])],
            [GUARD, ROOT, BUNDLE, ("SW2", ["interface gi0/4",
                                           "no switchport port-security mac-address sticky"])],
        ],
    )
    def test_other_right_repairs(self, repairs: list[Repair]) -> None:
        _state, assessment = _after(LABS[WEEKEND], *repairs)
        assert assessment.percentage == 100


@pytest.mark.parametrize(
    ("lab_id", "repairs"),
    [
        # Turning port security off.
        (WEEKEND, [GUARD, BUNDLE, ROOT,
                   ("SW2", ["interface gi0/4", "no switchport port-security"])]),
        # Moving PC-B into PC-A's VLAN, with or without a matching address.
        (ONE, [("SW1", ["interface gi0/3", "switchport access vlan 10"]),
               ("PC-B", ["ip address 192.168.10.20 255.255.255.0",
                         "ip default-gateway 192.168.10.1"])]),
        # Moving VLAN 20 to the wrong tag instead of correcting the tag.
        (THREE, [GATEWAY, PORT,
                 ("SW1", ["vlan 200", "interface gi0/1",
                          "switchport trunk allowed vlan add 200",
                          "interface gi0/3", "switchport access vlan 200"])]),
        # Moving PC-B's office to the mistyped network.
        (ROUTES, [NEXT_HOP,
                  ("R2", ["interface gi0/0/2", "ip address 192.168.2.1 255.255.255.0"]),
                  ("PC-B", ["ip address 192.168.2.10 255.255.255.0",
                            "ip default-gateway 192.168.2.1"]),
                  ("R3", ["ip route 192.168.2.0 255.255.255.0 10.0.23.1"])]),
        # Moving SRV1 to the mistyped address.
        (BRANCH, [PASSIVE, DEFAULT, NAT_LIST,
                  ("SRV1", ["ip address 192.168.40.11 255.255.255.0"])]),
    ],
)
def test_working_around_the_design_is_not_full_marks(
    lab_id: str, repairs: list[Repair]
) -> None:
    _state, assessment = _after(LABS[lab_id], *repairs)
    assert 85 <= assessment.earned_points < 100
    assert "Design Kept" in {r.category for r in assessment.failed_checks}


@pytest.mark.parametrize(
    ("lab_id", "device", "command", "evidence"),
    [
        (ONE, "SW1", "show interfaces trunk", r"Gi0/1 +10\n"),
        (THREE, "PC-A", "show running-config", "ip default-gateway 192.168.10.254"),
        (THREE, "R1", "show running-config", "encapsulation dot1[qQ] 200"),
        (THREE, "SW1", "show running-config", r"interface GigabitEthernet0/4[^!]*\n shutdown"),
        (ROUTES, "R1", "show running-config", "ip route 192.168.30.0 255.255.255.0 10.0.23.2"),
        (ROUTES, "R1", "show ip route", r"S +192\.168\.2\.0/24"),
        (ROUTES, "R1", "show ip route", r"(?s)\A(?!.*192\.168\.30\.0)"),
        (ROUTES, "R3", "show ip route", r"(?s)\A(?!.*192\.168\.20\.0)"),
        (OFFICE, "R1", "show running-config", "excluded-address 192.168.10.1 192.168.10.254"),
        (OFFICE, "R1", "show running-config", "default-router 192.168.20.254"),
        (OFFICE, "R1", "show access-lists", r"192\.168\.10\.0 0\.0\.0\.15"),
        (OFFICE, "R1", "show access-lists", r"(?s)\A(?!.*bootps)"),
        (BRANCH, "R3", "show ip protocols", r"Passive Interface\(s\):\n +GigabitEthernet0/0/0\n"),
        (BRANCH, "R3", "show ip ospf neighbor", r"(?s)\A(?!.*FULL)"),
        (BRANCH, "R2", "show ip route", "Gateway of last resort is not set"),
        (BRANCH, "R1", "show access-lists", r"(?s)\A(?!.*192\.168\.20\.0)"),
        (BRANCH, "R1", "show ip nat translations", r"203\.0\.113\.10 +192\.168\.40\.11"),
        (WEEKEND, "SW2", "show port-security interface gi0/4", "Secure-shutdown"),
        (WEEKEND, "SW2", "show port-security address", r"0211\.2233\.4455 +SecureSticky"),
        (WEEKEND, "SW3", "show interfaces gi0/2", "err-disabled"),
        (WEEKEND, "SW1", "show etherchannel summary", r"Po1\(SD\) .*Gi0/1\(I\)  Gi0/2\(I\)"),
        (WEEKEND, "SW1", "show running-config", "channel-group 1 mode passive"),
        (WEEKEND, "SW3", "show spanning-tree vlan 10", "This bridge is the root"),
    ],
)
def test_faults_can_be_found_with_show_commands(
    lab_id: str, device: str, command: str, evidence: str
) -> None:
    session = CliSession(build_initial_state(LABS[lab_id]), device)
    session.execute("enable")
    assert re.search(evidence, session.execute(command))


class TestInitialSubinterfaces:
    @staticmethod
    def _lab(**interface: object) -> dict:
        data = minimal_scenario_dict()
        data["topology"]["devices"].append(
            {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]}
        )
        data["initial_state"] = {"interfaces": [{"device": "R1", **interface}]}
        return data

    def test_created_with_its_tag_and_address(self) -> None:
        data = self._lab(interface="Gi0/0.10", encapsulation=10,
                         ip={"address": "10.0.0.1", "prefix": 24})
        interface = build_initial_state(parse_scenario(data)).get_interface("R1", "Gi0/0.10")
        assert interface.parent == "GigabitEthernet0/0"
        assert interface.encapsulation_vlan == 10
        assert interface.cidr == "10.0.0.1/24"

    @pytest.mark.parametrize(
        ("interface", "problem"),
        [
            ({"interface": "Gi0/9.10", "encapsulation": 10}, "GigabitEthernet0/9"),
            ({"interface": "Gi0/0", "encapsulation": 10}, "only valid on subinterfaces"),
            ({"device": "SW1", "interface": "Gi0/1.10", "encapsulation": 10}, "not a router"),
            ({"interface": "Gi0/0.10", "encapsulation": 5000}, "encapsulation"),
        ],
    )
    def test_mistakes_are_refused(self, interface: dict, problem: str) -> None:
        with pytest.raises(ScenarioError, match=problem):
            build_initial_state(parse_scenario(self._lab(**interface)))


class TestInitialRoutes:
    @staticmethod
    def _lab(**route: object) -> dict:
        data = minimal_scenario_dict()
        data["topology"]["devices"].append(
            {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]}
        )
        data["initial_state"] = {"routes": [
            {"device": "R1", "network": "10.1.0.0/16", "next_hop": "10.0.0.2", **route}
        ]}
        return data

    def test_configured_like_the_command(self) -> None:
        state = build_initial_state(parse_scenario(self._lab(distance=5)))
        session = CliSession(state, "R1")
        session.execute("enable")
        assert "ip route 10.1.0.0 255.255.0.0 10.0.0.2 5" in session.execute("sh run")

    @pytest.mark.parametrize(
        ("route", "problem"),
        [
            ({"device": "SW1"}, "SW1 is not a router"),
            ({"device": "R9"}, "R9"),
            ({"network": "10.1.0.5/16"}, "network"),
            ({"distance": 0}, "distance"),
        ],
    )
    def test_mistakes_are_refused(self, route: dict, problem: str) -> None:
        with pytest.raises(ScenarioError, match=problem):
            build_initial_state(parse_scenario(self._lab(**route)))


class TestInitialConfiguration:
    @staticmethod
    def _lab(commands: str, device: str = "R1") -> dict:
        data = minimal_scenario_dict()
        data["topology"]["devices"] += [
            {"name": "R1", "type": "router", "interfaces": [{"name": "Gi0/0"}]},
            {"name": "PC-A", "type": "pc", "interfaces": [{"name": "Ethernet0"}]},
        ]
        data["initial_state"] = {"configuration": [{"device": device, "commands": commands}]}
        return data

    def test_applied_as_if_typed(self) -> None:
        state = build_initial_state(parse_scenario(self._lab(
            "! comment\nip dhcp pool A\n network 10.0.0.0 /24\n\nexit\ninterface Gi0/0\n"
            " ip address 10.0.0.1 255.255.255.0\n"
        )))
        session = CliSession(state, "R1")
        session.execute("enable")
        config = session.execute("show running-config")
        assert " network 10.0.0.0 255.255.255.0" in config
        assert " ip address 10.0.0.1 255.255.255.0" in config

    @pytest.mark.parametrize(
        ("commands", "device", "problem"),
        [
            ("ip dhcp pool A\n netwrk 10.0.0.0", "R1", "'netwrk 10.0.0.0': % Invalid input"),
            ("vlan 10", "R1", "'vlan 10': % Invalid input"),
            ("do show running-config", "R1", "'do show running-config'"),
            ("end", "R1", "'end': leaves configuration mode"),
            ("connect SW1", "R1", "'connect SW1'"),
            ("hostname X", "R9", "configuration of R9"),
            # A host runs its own commands; a mistake there is refused the same way.
            ("ipv6 address 2001:db8::1", "PC-A", "'ipv6 address 2001:db8::1': % Invalid input"),
        ],
    )
    def test_mistakes_are_refused(self, commands: str, device: str, problem: str) -> None:
        with pytest.raises(ScenarioError, match=re.escape(problem)):
            build_initial_state(parse_scenario(self._lab(commands, device)))


def test_list_filters_by_every_level() -> None:
    result = CliRunner().invoke(
        app, ["list", "--difficulty", "Troubleshooting", "--scenarios-dir", str(SCENARIOS_DIR)]
    )
    assert result.exit_code == 0, result.output
    assert ONE in result.output
    assert "ccna-vlan-001" not in result.output


def test_files_load() -> None:
    for number in ("001", "002", "003", "004", "005"):
        path = SCENARIOS_DIR / "troubleshooting" / f"ccna-tshoot-{number}.yaml"
        assert load_scenario_file(path).difficulty.value == "troubleshooting"
