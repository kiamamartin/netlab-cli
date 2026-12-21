"""HSRP commands: ``standby`` on a router interface, and ``show standby``."""

from __future__ import annotations

from ipaddress import AddressValueError, IPv4Address, IPv4Network
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.hsrp import DEFAULT_PRIORITY, StandbyGroup, virtual_mac
from netlab.ios.parser import ArgumentError, CommandSpec

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.devices.interface import Interface
    from netlab.devices.router import Router
    from netlab.ios.machine import CliSession
    from netlab.network.state import NetworkState

_SETTINGS = ("ip", "priority", "preempt")


# --- Arguments --------------------------------------------------------------------


def _group_and_setting(tokens: list[str]) -> tuple[int, int, str | None]:
    """The group (0 when left out), where the setting starts, and which setting."""
    index, group = 0, 0
    if tokens and tokens[0].isdecimal():
        group = int(tokens[0])
        if group > 255:
            raise ArgumentError("expected a group from 0 to 255", index=0)
        index = 1
    if index == len(tokens):
        return group, index, None
    word = tokens[index].lower()
    matches = [s for s in _SETTINGS if s.startswith(word)] if word else []
    if len(matches) != 1:
        raise ArgumentError("expected ip, priority or preempt", index=index)
    return group, index, matches[0]


def validate_standby(tokens: list[str]) -> tuple[int, str, object]:
    """``[GROUP] ip A.B.C.D``, ``[GROUP] priority N`` or ``[GROUP] preempt``."""
    group, index, setting = _group_and_setting(tokens)
    if setting is None:
        raise ArgumentError("expected ip, priority or preempt", index=index)
    rest = tokens[index + 1 :]
    if setting == "preempt":
        if rest:
            raise ArgumentError("unexpected word", index=index + 1)
        return group, setting, True
    if len(rest) != 1:
        raise ArgumentError(
            "expected an address" if setting == "ip" else "expected a priority",
            index=index + 1 + min(len(rest), 1),
        )
    if setting == "ip":
        try:
            return group, setting, IPv4Address(rest[0])
        except AddressValueError as exc:
            raise ArgumentError("expected an address", index=index + 1) from exc
    if not (rest[0].isdecimal() and int(rest[0]) <= 255):
        raise ArgumentError("expected a priority from 0 to 255", index=index + 1)
    return group, setting, int(rest[0])


def validate_no_standby(tokens: list[str]) -> tuple[int, str | None]:
    """``GROUP`` removes the group; with a setting, only that setting goes back."""
    group, index, setting = _group_and_setting(tokens)
    if setting is None and index == 0:
        raise ArgumentError("expected a group", index=0)
    extra = index + 1 + (1 if setting in ("ip", "priority") else 0)
    if setting is not None and len(tokens) > extra:
        raise ArgumentError("unexpected word", index=extra)
    return group, setting


def validate_show_standby(tokens: list[str]) -> bool:
    if tokens and not "brief".startswith(tokens[0].lower()):
        raise ArgumentError("expected brief", index=0)
    return bool(tokens)


# --- Handlers -----------------------------------------------------------------------


class HsrpMixin:
    """``standby`` groups on router interfaces."""

    session: CliSession

    def cmd_standby(self, argument: object) -> str:
        group, setting, value = argument  # type: ignore[misc]
        self.session.require_router()
        interface = self.session.selected_interface()
        if setting == "ip" and interface.ip_address is not None:
            assert interface.prefix_length is not None
            network = IPv4Network(f"{interface.ip_address}/{interface.prefix_length}",
                                  strict=False)
            if value == interface.ip_address:
                raise InvalidOperationError(
                    f"Address {value} in group {group} is the address of this interface"
                )
            if value not in network:
                raise InvalidOperationError(
                    f"Address {value} in group {group} not within a subnet on this interface"
                )
        current = interface.standby.get(group, StandbyGroup())
        interface.standby = {**interface.standby, group: current.model_copy(
            update={setting: value}
        )}
        return ""

    def cmd_no_standby(self, argument: object) -> str:
        group, setting = argument  # type: ignore[misc]
        interface = self.session.selected_interface()
        if group not in interface.standby:
            return ""  # IOS says nothing
        groups = dict(interface.standby)
        if setting is None:
            groups.pop(group)
        else:
            default = StandbyGroup()
            groups[group] = groups[group].model_copy(update={setting: getattr(default, setting)})
        interface.standby = groups
        return ""

    def cmd_show_standby(self, brief: object) -> str:
        router = self.session.require_router()
        if brief:
            return show_standby_brief(self.session.state, router)
        return show_standby(self.session.state, router)


# --- Output -------------------------------------------------------------------------


def _groups(router: Router) -> list[tuple[Interface, int, StandbyGroup]]:
    return [
        (router.get_interface(name), group, settings)
        for name in router.interface_names
        for group, settings in sorted(router.get_interface(name).standby.items())
    ]


def _peers(
    state: NetworkState, router: Router, interface: Interface, group: int
) -> tuple[str, str]:
    """``(active, standby)`` as ``show standby brief`` names them."""
    from netlab.network.hsrp import members, role

    if role(state, router, interface, group) == "Init":
        return "unknown", "unknown"
    ranked = members(state, router, interface, group)

    def name(position: int) -> str:
        if position >= len(ranked):
            return "unknown"
        member = ranked[position]
        return "local" if member.router is router else str(member.interface.ip_address)

    return name(0), name(1)


def show_standby_brief(state: NetworkState, router: Router) -> str:
    from netlab.network.hsrp import role, virtual_ip

    lines = [
        "                     P indicates configured to preempt.",
        "                     |",
        f"{'Interface':<12}{'Grp':<5}{'Pri':<4}P {'State':<8}{'Active':<16}"
        f"{'Standby':<16}Virtual IP",
    ]
    for interface, group, settings in _groups(router):
        active, standby = _peers(state, router, interface, group)
        address = virtual_ip(state, router, interface, group)
        lines.append(
            f"{interface.short_name:<12}{group:<5}{settings.priority:<4}"
            f"{'P' if settings.preempt else ' '} "
            f"{role(state, router, interface, group):<8}{active:<16}{standby:<16}"
            f"{address or 'unknown'}"
        )
    return "\n".join(lines)


def show_standby(state: NetworkState, router: Router) -> str:
    from netlab.network.hsrp import role, virtual_ip

    blocks = []
    for interface, group, settings in _groups(router):
        active, standby = _peers(state, router, interface, group)
        address = virtual_ip(state, router, interface, group)
        blocks.append("\n".join([
            f"{interface.name} - Group {group}",
            f"  State is {role(state, router, interface, group)}",
            f"  Virtual IP address is {address or 'unknown'}",
            f"  Active virtual MAC address is {virtual_mac(group)}",
            f"  Preemption {'enabled' if settings.preempt else 'disabled'}",
            f"  Active router is {active}",
            f"  Standby router is {standby}",
            f"  Priority {settings.priority} (configured {settings.priority})",
        ]))
    return "\n".join(blocks)


def interface_config_lines(interface: Interface) -> list[str]:
    lines = []
    for group, settings in sorted(interface.standby.items()):
        prefix = " standby" if group == 0 else f" standby {group}"
        if settings.ip is not None:
            lines.append(f"{prefix} ip {settings.ip}")
        if settings.priority != DEFAULT_PRIORITY:
            lines.append(f"{prefix} priority {settings.priority}")
        if settings.preempt:
            lines.append(f"{prefix} preempt")
    return lines


# --- Registration -------------------------------------------------------------------


def hsrp_specs() -> list[CommandSpec]:
    interface = ConfigMode.INTERFACE_CONFIG
    specs = [
        CommandSpec(name="standby", mode=interface, pattern=("stan",),
                    argument="[GROUP] ip A.B.C.D|priority N|preempt", argument_max=3,
                    multi_validator=validate_standby,
                    description="HSRP: share a gateway address with another router"),
        CommandSpec(name="no standby", mode=interface, pattern=("no", "stan"),
                    argument="GROUP [ip|priority|preempt]", argument_max=3,
                    multi_validator=validate_no_standby),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.append(CommandSpec(name="show standby", mode=mode, pattern=("sh", "stan"),
                                 argument="[brief]", argument_min=0, argument_max=1,
                                 multi_validator=validate_show_standby,
                                 description="HSRP groups: state, virtual address, peers"))
    return specs


__all__ = [
    "HsrpMixin",
    "hsrp_specs",
    "interface_config_lines",
    "show_standby",
    "show_standby_brief",
]
