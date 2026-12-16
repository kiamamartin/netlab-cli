"""Spanning tree commands on switches, and their output."""

from __future__ import annotations

from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidInputError, InvalidOperationError
from netlab.devices.interface import Interface, format_vlan_list, parse_vlan_list
from netlab.devices.switch import Switch
from netlab.ios.parser import ArgumentError, CommandSpec
from netlab.network.spanning_tree import SpanningTree, priority_to_win, spanning_tree
from netlab.network.state import NetworkState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession

_SECONDARY = 28672
_MAX_COST = 200_000_000


# --- Arguments --------------------------------------------------------------------


def _word(tokens: list[str], index: int, *words: str) -> str:
    """The word ``tokens[index]`` abbreviates."""
    if index >= len(tokens):
        raise ArgumentError(f"expected {' or '.join(words)}", index=len(tokens))
    found = [word for word in words if word.startswith(tokens[index].lower())]
    if len(found) != 1:
        raise ArgumentError(f"expected {' or '.join(words)}", index=index)
    return found[0]


def _number(tokens: list[str], index: int, low: int, high: int, step: int = 1) -> int:
    if index >= len(tokens):
        raise ArgumentError("missing number", index=len(tokens))
    token = tokens[index]
    valid = token.isascii() and token.isdecimal() and low <= int(token) <= high
    if not valid or int(token) % step:
        raise ArgumentError(f"expected {low}-{high}", index=index)
    return int(token)


def _vlans(tokens: list[str]) -> frozenset[int]:
    try:
        return parse_vlan_list(tokens[0])
    except Exception as exc:
        raise ArgumentError(str(exc), index=0) from exc


def _end(tokens: list[str], length: int) -> None:
    if len(tokens) > length:
        raise ArgumentError("unexpected word", index=length)


def validate_vlan_setting(tokens: list[str]) -> tuple[frozenset[int], int | str]:
    """``LIST priority N`` or ``LIST root primary|secondary``."""
    vlans = _vlans(tokens)
    if _word(tokens, 1, "priority", "root") == "root":
        value: int | str = _word(tokens, 2, "primary", "secondary")
    else:
        value = _number(tokens, 2, 0, 61440, step=4096)
    _end(tokens, 3)
    return vlans, value


def validate_no_vlan_setting(tokens: list[str]) -> frozenset[int]:
    """``LIST priority [N]`` or ``LIST root [primary|secondary]``."""
    if len(tokens) > 2:
        return validate_vlan_setting(tokens)[0]
    vlans = _vlans(tokens)
    _word(tokens, 1, "priority", "root")
    return vlans


def validate_vlan_cost(tokens: list[str]) -> tuple[frozenset[int], int]:
    """``LIST cost N``."""
    vlans = _vlans(tokens)
    _word(tokens, 1, "cost")
    _end(tokens, 3)
    return vlans, _number(tokens, 2, 1, _MAX_COST)


def validate_no_vlan_cost(tokens: list[str]) -> frozenset[int]:
    """``LIST cost [N]``."""
    if len(tokens) > 2:
        return validate_vlan_cost(tokens)[0]
    vlans = _vlans(tokens)
    _word(tokens, 1, "cost")
    return vlans


def _validate_cost(token: str) -> int:
    return _number([token], 0, 1, _MAX_COST)


def _one_of(*words: str):  # noqa: ANN202 - a small closure
    return lambda token: _word([token], 0, *words)


def validate_show_vlan(tokens: list[str]) -> int:
    """``vlan ID``."""
    _word(tokens, 0, "vlan")
    return _number(tokens, 1, 1, 4094)


# --- Handlers ---------------------------------------------------------------------


class SpanningTreeMixin:
    """Priorities, costs, PortFast, BPDU guard and ``show spanning-tree``."""

    session: CliSession

    def _tree_port(self, *, edge: bool = False) -> Interface:
        """``edge`` settings are for ports with a host, so not for a port-channel."""
        interface = self.session.selected_interface()
        if interface.is_virtual and (edge or interface.channel_number is None):
            raise InvalidInputError(f"{interface.name} takes no part in spanning tree")
        return interface

    def cmd_stp_mode(self, mode: object) -> str:
        self.session.require_switch().stp_mode = mode  # type: ignore[assignment]
        return ""

    def cmd_no_stp_mode(self, _argument: object) -> str:
        return self.cmd_stp_mode("pvst")

    def cmd_stp_vlan(self, argument: object) -> str:
        """``spanning-tree vlan`` sets priorities here, and costs on a port."""
        vlans, value = argument  # type: ignore[misc]
        if self.session.mode is ConfigMode.INTERFACE_CONFIG:
            port = self._tree_port()
            port.stp_vlan_costs = port.stp_vlan_costs | dict.fromkeys(vlans, value)
            return ""
        switch = self.session.require_switch()
        priorities = {}
        for vlan in sorted(vlans):
            if value == "primary":
                priority = priority_to_win(self.session.state, switch, vlan)
                if priority is None:
                    raise InvalidOperationError(
                        f"Failed to make the bridge root for VLAN{vlan:04d}: another switch "
                        "has a very low priority. Set priority 0 here, or raise it there"
                    )
            else:
                priority = _SECONDARY if value == "secondary" else value
            priorities[vlan] = priority
        switch.stp_priorities = switch.stp_priorities | priorities
        return ""

    def cmd_no_stp_vlan(self, vlans: object) -> str:
        if self.session.mode is ConfigMode.INTERFACE_CONFIG:
            port = self._tree_port()
            port.stp_vlan_costs = {
                v: cost for v, cost in port.stp_vlan_costs.items() if v not in vlans  # type: ignore[operator]
            }
            return ""
        switch = self.session.require_switch()
        switch.stp_priorities = {
            v: priority for v, priority in switch.stp_priorities.items() if v not in vlans  # type: ignore[operator]
        }
        return ""

    def cmd_stp_portfast_default(self, _argument: object) -> str:
        self.session.require_switch().portfast_default = True
        return ""

    def cmd_no_stp_portfast_default(self, _argument: object) -> str:
        self.session.require_switch().portfast_default = False
        return ""

    def cmd_stp_bpduguard_default(self, _argument: object) -> str:
        self.session.require_switch().bpduguard_default = True
        return ""

    def cmd_no_stp_bpduguard_default(self, _argument: object) -> str:
        self.session.require_switch().bpduguard_default = False
        return ""

    def cmd_stp_cost(self, cost: object) -> str:
        self._tree_port().stp_cost = cost  # type: ignore[assignment]
        return ""

    def cmd_no_stp_cost(self, _argument: object) -> str:
        self._tree_port().stp_cost = None
        return ""

    def cmd_stp_portfast(self, word: object) -> str:
        self._tree_port(edge=True).portfast = word != "disable"
        return ""

    def cmd_no_stp_portfast(self, _argument: object) -> str:
        self._tree_port(edge=True).portfast = None
        return ""

    def cmd_stp_bpduguard(self, word: object) -> str:
        self._tree_port(edge=True).bpduguard = word == "enable"
        return ""

    def cmd_no_stp_bpduguard(self, _argument: object) -> str:
        self._tree_port(edge=True).bpduguard = None
        return ""

    def cmd_show_spanning_tree(self, vlan: object) -> str:
        only = None if vlan is None else int(str(vlan))
        return show_spanning_tree(self.session.state, self.session.require_switch(), only)


# --- Text -------------------------------------------------------------------------


def show_spanning_tree(state: NetworkState, switch: Switch, only: int | None = None) -> str:
    """Render ``show spanning-tree [vlan ID]``, without the timers of a real switch."""
    wanted = sorted(switch.vlans) if only is None else [only]
    trees = [tree for vlan in wanted if (tree := spanning_tree(state, switch, vlan)) is not None]
    if trees:
        return "\n\n".join(_tree_text(switch, tree) for tree in trees)
    if only is None:
        return "No spanning tree instance exists."
    return f"Spanning tree instance(s) for vlan {only} does not exist."


def _tree_text(switch: Switch, tree: SpanningTree) -> str:
    protocol = "rstp" if switch.stp_mode == "rapid-pvst" else "ieee"
    lines = [
        f"VLAN{tree.vlan:04d}",
        f"  Spanning tree enabled protocol {protocol}",
        f"  Root ID    Priority    {tree.root[0]}",
        f"             Address     {tree.root[1]}",
    ]
    if tree.root_port is None:
        lines.append("             This bridge is the root")
    else:
        port = tree.root_port
        lines += [
            f"             Cost        {tree.cost}",
            f"             Port        {port.number} ({port.interface.name})",
        ]
    lines += [
        "",
        f"  Bridge ID  Priority    {tree.bridge[0]}  "
        f"(priority {tree.bridge[0] - tree.vlan} sys-id-ext {tree.vlan})",
        f"             Address     {tree.bridge[1]}",
        "",
        "Interface           Role Sts Cost      Prio.Nbr Type",
        "------------------- ---- --- --------- -------- --------------------------------",
    ]
    lines += [
        f"{port.interface.short_name:<20}{port.role} {'FWD' if port.forwards else 'BLK'} "
        f"{port.cost:<10}{f'128.{port.number}':<9}{'P2p Edge' if port.edge else 'P2p'}"
        for port in tree.ports
    ]
    return "\n".join(lines)


def config_lines(switch: Switch) -> list[str]:
    """The global lines as ``show running-config`` prints them."""
    lines = []
    if switch.stp_mode != "pvst":
        lines.append(f"spanning-tree mode {switch.stp_mode}")
    if switch.portfast_default:
        lines.append("spanning-tree portfast default")
    if switch.bpduguard_default:
        lines.append("spanning-tree portfast bpduguard default")
    lines += [
        f"spanning-tree vlan {vlans} priority {priority}"
        for vlans, priority in _grouped(switch.stp_priorities)
    ]
    return lines


def interface_config_lines(interface: Interface) -> list[str]:
    """The lines of one port as ``show running-config`` prints them."""
    lines = []
    if interface.portfast is not None:
        lines.append(" spanning-tree portfast" + ("" if interface.portfast else " disable"))
    if interface.bpduguard is not None:
        word = "enable" if interface.bpduguard else "disable"
        lines.append(f" spanning-tree bpduguard {word}")
    if interface.stp_cost is not None:
        lines.append(f" spanning-tree cost {interface.stp_cost}")
    lines += [
        f" spanning-tree vlan {vlans} cost {cost}"
        for vlans, cost in _grouped(interface.stp_vlan_costs)
    ]
    return lines


def _grouped(values: dict[int, int]) -> list[tuple[str, int]]:
    """VLANs that share a value on one line, as IOS prints them."""
    return [
        (format_vlan_list(v for v in values if values[v] == value), value)
        for value in dict.fromkeys(values[vlan] for vlan in sorted(values))
    ]


# --- Registration -----------------------------------------------------------------


def stp_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on switches."""
    config, interface = ConfigMode.GLOBAL_CONFIG, ConfigMode.INTERFACE_CONFIG
    modes = _one_of("pvst", "rapid-pvst")
    fast, guard = _one_of("edge", "disable"), _one_of("enable", "disable")
    specs = [
        CommandSpec(
            name="spanning-tree mode", mode=config, pattern=("sp", "m"),
            argument="pvst|rapid-pvst", argument_validator=modes,
            description="Classic or rapid spanning tree",
        ),
        CommandSpec(
            name="no spanning-tree mode", mode=config, pattern=("no", "sp", "m"),
            argument="[pvst|rapid-pvst]", argument_min=0, argument_validator=modes,
        ),
        CommandSpec(
            name="spanning-tree vlan", mode=config, pattern=("sp", "v"),
            argument="LIST priority N|root primary|root secondary", argument_max=3,
            multi_validator=validate_vlan_setting, description="Decide which switch is the root",
        ),
        CommandSpec(
            name="no spanning-tree vlan", mode=config, pattern=("no", "sp", "v"),
            argument="LIST priority|root", argument_max=3,
            multi_validator=validate_no_vlan_setting,
        ),
        CommandSpec(
            name="spanning-tree portfast default", mode=config, pattern=("sp", "p", "d"),
            description="PortFast on every port that is not a trunk",
        ),
        CommandSpec(
            name="no spanning-tree portfast default", mode=config,
            pattern=("no", "sp", "p", "d"),
        ),
        CommandSpec(
            name="spanning-tree portfast bpduguard default", mode=config,
            pattern=("sp", "p", "b", "d"), description="BPDU guard on every PortFast port",
        ),
        CommandSpec(
            name="no spanning-tree portfast bpduguard default", mode=config,
            pattern=("no", "sp", "p", "b", "d"),
        ),
        CommandSpec(
            name="spanning-tree cost", mode=interface, pattern=("sp", "c"), argument="COST",
            argument_validator=_validate_cost, description="Cost of reaching the root from here",
        ),
        CommandSpec(
            name="no spanning-tree cost", mode=interface, pattern=("no", "sp", "c"),
            argument="[COST]", argument_min=0, argument_validator=_validate_cost,
        ),
        CommandSpec(
            name="spanning-tree vlan", mode=interface, pattern=("sp", "v"),
            argument="LIST cost N", argument_max=3, multi_validator=validate_vlan_cost,
            description="Cost of this port for some VLANs",
        ),
        CommandSpec(
            name="no spanning-tree vlan", mode=interface, pattern=("no", "sp", "v"),
            argument="LIST cost", argument_max=3, multi_validator=validate_no_vlan_cost,
        ),
        CommandSpec(
            name="spanning-tree portfast", mode=interface, pattern=("sp", "p"),
            argument="[edge|disable]", argument_min=0, argument_validator=fast,
            description="For a port with a PC behind it",
        ),
        CommandSpec(
            name="no spanning-tree portfast", mode=interface, pattern=("no", "sp", "p"),
            argument="[edge|disable]", argument_min=0, argument_validator=fast,
        ),
        CommandSpec(
            name="spanning-tree bpduguard", mode=interface, pattern=("sp", "b"),
            argument="enable|disable", argument_validator=guard,
            description="Take the port down if a switch is behind it",
        ),
        CommandSpec(
            name="no spanning-tree bpduguard", mode=interface, pattern=("no", "sp", "b"),
            argument="[enable|disable]", argument_min=0, argument_validator=guard,
        ),
    ]
    specs += [
        CommandSpec(
            name="show spanning-tree", mode=mode, pattern=("sh", "sp"), argument="[vlan ID]",
            argument_min=0, argument_max=2, multi_validator=validate_show_vlan,
            description="Show the root, and the role of each port",
        )
        for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC)
    ]
    return specs


__all__ = [
    "SpanningTreeMixin",
    "config_lines",
    "interface_config_lines",
    "show_spanning_tree",
    "stp_specs",
]
