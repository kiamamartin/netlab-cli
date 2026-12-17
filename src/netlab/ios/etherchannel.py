"""EtherChannel commands on switches, and their output."""

from __future__ import annotations

from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidInputError, InvalidInterfaceError, InvalidOperationError
from netlab.devices.interface import Interface
from netlab.devices.switch import CHANNEL_PROTOCOLS, Switch
from netlab.ios.parser import ArgumentError, CommandSpec, validate_interface_tokens
from netlab.ios.stp import _end, _number, _word
from netlab.network.state import NetworkState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession

_MAX_GROUP = 48


def validate_channel_group(tokens: list[str]) -> tuple[int, str]:
    """``N mode active|passive|desirable|auto|on``."""
    group = _number(tokens, 0, 1, _MAX_GROUP)
    _word(tokens, 1, "mode")
    mode = _word(tokens, 2, *CHANNEL_PROTOCOLS)
    _end(tokens, 3)
    return group, mode


def validate_no_channel_group(tokens: list[str]) -> None:
    """``[N [mode ...]]``."""
    _number(tokens, 0, 1, _MAX_GROUP)


def validate_summary(token: str) -> str:
    try:
        return _word([token], 0, "summary")
    except ArgumentError as exc:
        raise ArgumentError("expected summary", index=0) from exc


class EtherChannelMixin:
    """``channel-group`` and ``show etherchannel summary``."""

    session: CliSession

    def _member_port(self) -> Interface:
        interface = self.session.selected_interface()
        if interface.is_virtual:
            raise InvalidInputError(f"{interface.name} cannot join a channel group")
        return interface

    def cmd_channel_group(self, argument: object) -> str:
        group, mode = argument  # type: ignore[misc]
        port, switch = self._member_port(), self.session.require_switch()
        for name in switch.channel_members(group):
            other = switch.get_interface(name)
            if name == port.name or other.channel_mode is None:
                continue
            if CHANNEL_PROTOCOLS[other.channel_mode] != CHANNEL_PROTOCOLS[mode]:
                raise InvalidOperationError(
                    f"Command rejected: {other.short_name} in channel group {group} uses mode "
                    f"{other.channel_mode}, which does not go with {mode}"
                )
        if port.port_security:
            raise InvalidOperationError(
                f"Command rejected: {port.short_name} has port security, which does not "
                "go with a channel group"
            )
        switch.join_channel(port, group, mode)
        return ""

    def cmd_no_channel_group(self, _argument: object) -> str:
        port = self._member_port()
        port.channel_group = port.channel_mode = None
        return ""

    def cmd_show_etherchannel(self, _argument: object) -> str:
        return show_etherchannel_summary(self.session.state, self.session.require_switch())

    def cmd_show_mac_address_table(self, argument: object) -> str:
        vlan, port = argument if argument is not None else (None, None)  # type: ignore[misc]
        switch = self.session.require_switch()
        if port is not None:
            switch.get_interface(port)
        return show_mac_address_table(self.session.state, switch, vlan, port)


def show_etherchannel_summary(state: NetworkState, switch: Switch) -> str:
    """Render ``show etherchannel summary``."""
    groups = switch.channel_groups
    lines = [
        "Flags:  D - down        P - bundled in port-channel",
        "        I - stand-alone s - suspended",
        "        S - Layer2      U - in use",
        "",
        f"Number of channel-groups in use: {len(groups)}",
        f"Number of aggregators:           {len(groups)}",
        "",
        "Group  Port-channel  Protocol    Ports",
        "------+-------------+-----------+-----------------------------------------------",
    ]
    for group in groups:
        bundled = state.topology.bundled_ports(switch.node_id, group)
        ports = []
        protocol = "-"
        for name in switch.channel_members(group):
            port = switch.get_interface(name)
            protocol = CHANNEL_PROTOCOLS[port.channel_mode or "on"]
            if name in bundled:
                flag = "P"
            elif switch.is_suspended(port):
                flag = "s"
            else:
                flag = "I" if state.interface_is_up(switch.node_id, name) else "D"
            ports.append(f"{port.short_name}({flag})")
        channel = f"Po{group}(S{'U' if bundled else 'D'})"
        lines.append(f"{group:<7}{channel:<15}{protocol:<12}{'  '.join(ports)}".rstrip())
    return "\n".join(lines)


def show_mac_address_table(
    state: NetworkState, switch: Switch, vlan: int | None, port: str | None
) -> str:
    """Render ``show mac address-table [vlan N | interface X]``."""
    from netlab.network.mac_table import mac_table  # imports ping_path, which is heavy

    entries = [
        entry for entry in mac_table(state, switch)
        if (vlan is None or entry.vlan == vlan)
        and (port is None or entry.port == switch.get_interface(port).short_name)
    ]
    lines = [
        "          Mac Address Table",
        "-------------------------------------------",
        "",
        "Vlan    Mac Address       Type        Ports",
        "----    -----------       --------    -----",
    ]
    lines += [
        f"{e.vlan:>4}    {e.address}    {'STATIC' if e.secure else 'DYNAMIC':<12}{e.port}"
        for e in entries
    ]
    lines.append(f"Total Mac Addresses for this criterion: {len(entries)}")
    return "\n".join(lines)


def validate_mac_filter(tokens: list[str]) -> tuple[int | None, str | None]:
    """``[dynamic] [vlan N | interface X]``."""
    if tokens and "dynamic".startswith(tokens[0].lower()) and tokens[0].lower().startswith("d"):
        tokens = tokens[1:]
        offset = 1
    else:
        offset = 0
    if not tokens:
        return None, None
    try:
        which = _word(tokens, 0, "vlan", "interface")
        if which == "vlan":
            _end(tokens, 2)
            return _number(tokens, 1, 1, 4094), None
        if len(tokens) < 2:
            raise ArgumentError("missing interface", index=1)
        return None, validate_interface_tokens(tokens[1:])
    except ArgumentError as exc:
        raise ArgumentError(str(exc), index=exc.index + offset) from exc
    except InvalidInterfaceError as exc:
        raise ArgumentError(str(exc), index=1 + offset) from exc


def interface_config_lines(interface: Interface) -> list[str]:
    if interface.channel_group is None:
        return []
    return [f" channel-group {interface.channel_group} mode {interface.channel_mode}"]


def etherchannel_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on switches."""
    interface = ConfigMode.INTERFACE_CONFIG
    specs = [
        CommandSpec(
            name="channel-group", mode=interface, pattern=("ch",),
            argument="N mode active|passive|desirable|auto|on", argument_max=3,
            multi_validator=validate_channel_group,
            description="Bundle this port with others into one link",
        ),
        CommandSpec(
            name="no channel-group", mode=interface, pattern=("no", "ch"),
            argument="[N]", argument_min=0, argument_max=3,
            multi_validator=validate_no_channel_group,
        ),
    ]
    specs += [
        CommandSpec(
            name="show etherchannel", mode=mode, pattern=("sh", "eth"), argument="summary",
            argument_validator=validate_summary,
            description="Show the bundles and the state of each port",
        )
        for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC)
    ]
    specs += [
        CommandSpec(
            name="show mac address-table", mode=mode, pattern=("sh", "m", "a"),
            argument="[dynamic] [vlan ID|interface IF]", argument_min=0, argument_max=4,
            multi_validator=validate_mac_filter,
            description="Show which address the switch hears on which port",
        )
        for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC)
    ]
    return specs


__all__ = [
    "EtherChannelMixin",
    "etherchannel_specs",
    "interface_config_lines",
    "show_etherchannel_summary",
    "show_mac_address_table",
]
