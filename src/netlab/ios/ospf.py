"""OSPF commands on routers, and their output."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.ospf import OspfNetwork, OspfProcess
from netlab.devices.router import Router
from netlab.ios.parser import ArgumentError, CommandSpec, validate_interface_tokens
from netlab.network.ospf import (
    designated,
    interface_cost,
    is_area_border,
    neighbors,
    ospf_interfaces,
    router_id,
)
from netlab.network.state import NetworkState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession


# --- Arguments --------------------------------------------------------------------


def _number(low: int, high: int, what: str):  # noqa: ANN202 - a small closure
    def validate(token: str) -> int:
        if not (token.isascii() and token.isdecimal() and low <= int(token) <= high):
            raise ValueError(f"{what} is {low}-{high}")
        return int(token)

    return validate


def validate_ospf_network(tokens: list[str]) -> OspfNetwork:
    """``A.B.C.D WILDCARD area N``."""
    values = []
    for index, token in enumerate(tokens[:2]):
        try:
            values.append(int(IPv4Address(token)))
        except ValueError as exc:
            raise ArgumentError(str(exc), index=index) from exc
    if len(values) < 2:
        raise ArgumentError("missing wildcard", index=len(tokens))
    address, wildcard = values
    if wildcard & (wildcard + 1):  # a mask such as 255.255.255.0, or one with gaps
        raise ArgumentError("expected a wildcard mask such as 0.0.0.255", index=1)
    if len(tokens) > 2 and not (tokens[2] and "area".startswith(tokens[2].lower())):
        raise ArgumentError("expected area", index=2)
    if len(tokens) < 4:
        raise ArgumentError("missing area", index=len(tokens))
    try:
        area = _number(0, 0xFFFFFFFF, "area")(tokens[3])
    except ValueError as exc:
        raise ArgumentError(str(exc), index=3) from exc
    prefix = 32 - wildcard.bit_length()
    return OspfNetwork(network=IPv4Network((address, prefix), strict=False), area=area)


def validate_router_id(token: str) -> IPv4Address:
    address = IPv4Address(token)
    if int(address) == 0:
        raise ValueError("0.0.0.0 is not a router ID")
    return address


def validate_always(token: str) -> bool:
    if not "always".startswith(token.lower()):
        raise ValueError("expected always")
    return True


# --- Handlers ---------------------------------------------------------------------


class OspfConfigMixin:
    """The OSPF process, its interfaces and its show commands."""

    session: CliSession

    def open_ospf(self, process_id: int) -> None:
        """Create the process if needed, for ``router ospf``."""
        router = self.session.require_router()
        if router.ospf is None:
            router.ospf = OspfProcess(process_id=process_id)
        elif router.ospf.process_id != process_id:
            raise InvalidOperationError(
                f"OSPF {router.ospf.process_id} is running; only one process is supported"
            )

    def cmd_no_router_ospf(self, process_id: object) -> str:
        router = self.session.require_router()
        if router.ospf is None or router.ospf.process_id != process_id:
            raise InvalidOperationError(f"OSPF {process_id} is not running")
        router.ospf = None
        return ""

    def _change_ospf(self, **values: object) -> str:
        router = self.session.require_router()
        assert router.ospf is not None
        router.ospf = router.ospf.model_copy(update=values)
        return ""

    def _ospf(self) -> OspfProcess:
        process = self.session.require_router().ospf
        if process is None:  # deleted from another mode while this one was open
            raise InvalidOperationError("OSPF is not running")
        return process

    def cmd_router_id(self, address: object) -> str:
        self._ospf()
        return self._change_ospf(router_id=address)

    def cmd_no_router_id(self, _argument: object) -> str:
        self._ospf()
        return self._change_ospf(router_id=None)

    def cmd_ospf_network(self, argument: object) -> str:
        assert isinstance(argument, OspfNetwork)
        # One area per network: entering it again moves it.
        kept = [n for n in self._ospf().networks if n.network != argument.network]
        return self._change_ospf(networks=(*kept, argument))

    def cmd_no_ospf_network(self, argument: object) -> str:
        networks = self._ospf().networks
        if argument not in networks:
            raise InvalidOperationError("No matching network statement to delete")
        return self._change_ospf(networks=tuple(n for n in networks if n != argument))

    def cmd_passive_interface(self, name: object) -> str:
        passive = self._ospf().passive
        canonical = self.session.require_router().get_interface(str(name)).name
        if canonical in passive:
            return ""
        return self._change_ospf(passive=(*passive, canonical))

    def cmd_no_passive_interface(self, name: object) -> str:
        passive = self._ospf().passive
        return self._change_ospf(passive=tuple(p for p in passive if p != name))

    def cmd_default_originate(self, always: object) -> str:
        self._ospf()
        return self._change_ospf(default_originate=True, default_always=bool(always))

    def cmd_no_default_originate(self, _argument: object) -> str:
        self._ospf()
        return self._change_ospf(default_originate=False, default_always=False)

    def cmd_ospf_cost(self, cost: object) -> str:
        self.session.selected_interface().ospf_cost = cost  # type: ignore[assignment]
        return ""

    def cmd_no_ospf_cost(self, _argument: object) -> str:
        self.session.selected_interface().ospf_cost = None
        return ""

    def cmd_show_ospf_neighbor(self, _argument: object) -> str:
        return show_ospf_neighbor(self.session.state, self.session.require_router())

    def cmd_show_ospf_interfaces(self, _argument: object) -> str:
        return show_ospf_interface_brief(self.session.state, self.session.require_router())

    def cmd_show_ip_protocols(self, _argument: object) -> str:
        return show_ip_protocols(self.session.state, self.session.require_router())


# --- Text -------------------------------------------------------------------------

_ROLES = ("DR", "BDR")


def _role(order: list[IPv4Address], identity: IPv4Address | None) -> str:
    position = order.index(identity) if identity in order else len(_ROLES)
    return _ROLES[position] if position < len(_ROLES) else "DROTHER"


def show_ospf_neighbor(state: NetworkState, router: Router) -> str:
    """Render ``show ip ospf neighbor``, without the timers of a real router."""
    lines = [f"{'Neighbor ID':<16}{'Pri':<6}{'State':<16}{'Address':<16}Interface"]
    for neighbor in neighbors(state, router):
        order = designated(state, router, neighbor.interface)
        identity = router_id(state, neighbor.router)
        role = _role(order, identity)
        both_other = role == _role(order, router_id(state, router)) == "DROTHER"
        condition = "2WAY" if both_other else "FULL"
        lines.append(
            f"{str(identity):<16}{1:<6}{condition + '/' + role:<16}"
            f"{str(neighbor.remote.ip_address):<16}{neighbor.interface.name}"
        )
    return "\n".join(lines)


def show_ospf_interface_brief(state: NetworkState, router: Router) -> str:
    """Render ``show ip ospf interface brief``."""
    lines = [
        f"{'Interface':<13}{'PID':<6}{'Area':<16}{'IP Address/Mask':<20}{'Cost':<6}"
        f"{'State':<8}Nbrs F/C"
    ]
    everyone = neighbors(state, router)
    for interface, area in ospf_interfaces(state, router):
        assert router.ospf is not None
        order = designated(state, router, interface)
        count = sum(n.interface.name == interface.name for n in everyone)
        role = _role(order, router_id(state, router))
        # Two routers that are neither DR nor BDR stay at 2WAY.
        full = min(count, 2) if role == "DROTHER" else count
        shown = "LOOP" if interface.name.startswith("Loopback") else role.replace("HER", "H")
        lines.append(
            f"{interface.short_name:<13}{router.ospf.process_id:<6}{area:<16}"
            f"{str(interface.cidr):<20}{interface_cost(interface):<6}{shown:<8}{full}/{count}"
        )
    return "\n".join(lines)


def show_ip_protocols(state: NetworkState, router: Router) -> str:
    """Render ``show ip protocols``: what the OSPF process is set to do."""
    process = router.ospf
    if process is None:
        return "No routing protocol is running."
    lines = [
        f'Routing Protocol is "ospf {process.process_id}"',
        f"  Router ID {router_id(state, router) or 'not set: no interface has an address'}",
    ]
    areas = sorted({area for _interface, area in ospf_interfaces(state, router)})
    if is_area_border(state, router):
        lines.append("  It is an area border router")
    if areas:
        lines.append(f"  Number of areas in this router is {len(areas)}: "
                     + ", ".join(f"area {area}" for area in areas))
    if process.default_originate:
        lines.append("  Passes on the default route" + (" (always)" * process.default_always))
    lines.append("  Routing for Networks:")
    lines.extend(f"    {_network_text(network)}" for network in process.networks)
    if process.passive:
        lines.append("  Passive Interface(s):")
        lines.extend(f"    {name}" for name in process.passive)
    lines.append("  Distance: (default is 110)")
    return "\n".join(lines)


def _network_text(network: OspfNetwork) -> str:
    return f"{network.network.network_address} {network.network.hostmask} area {network.area}"


def config_lines(router: Router) -> list[str]:
    """The process as ``show running-config`` prints it."""
    process = router.ospf
    if process is None:
        return []
    lines = [f"router ospf {process.process_id}"]
    if process.router_id is not None:
        lines.append(f" router-id {process.router_id}")
    lines.extend(f" passive-interface {name}" for name in process.passive)
    lines.extend(f" network {_network_text(network)}" for network in process.networks)
    if process.default_originate:
        always = " always" if process.default_always else ""
        lines.append(f" default-information originate{always}")
    return lines


# --- Registration -----------------------------------------------------------------


def ospf_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on routers."""
    config, process = ConfigMode.GLOBAL_CONFIG, ConfigMode.ROUTER_CONFIG
    interface = ConfigMode.INTERFACE_CONFIG
    process_id = _number(1, 65535, "process ID")
    specs = [
        CommandSpec(
            name="router ospf", mode=config, pattern=("ro", "o"), argument="PROCESS-ID",
            argument_validator=process_id, description="Configure OSPF",
        ),
        CommandSpec(
            name="no router ospf", mode=config, pattern=("no", "ro", "o"),
            argument="PROCESS-ID", argument_validator=process_id,
        ),
        CommandSpec(
            name="network", mode=process, pattern=("n",), argument="A.B.C.D WILDCARD area N",
            argument_max=4, multi_validator=validate_ospf_network,
            description="Run OSPF on the interfaces in here",
        ),
        CommandSpec(
            name="no network", mode=process, pattern=("no", "n"),
            argument="A.B.C.D WILDCARD area N", argument_max=4,
            multi_validator=validate_ospf_network,
        ),
        CommandSpec(
            name="router-id", mode=process, pattern=("router-",), argument="A.B.C.D",
            argument_validator=validate_router_id, description="Name of this router in OSPF",
        ),
        CommandSpec(
            name="no router-id", mode=process, pattern=("no", "router-"), argument="[A.B.C.D]",
            argument_min=0,
        ),
        CommandSpec(
            name="passive-interface", mode=process, pattern=("p",), argument="TYPE/NUM",
            argument_max=2, multi_validator=validate_interface_tokens,
            description="Advertise it, but look for no neighbours",
        ),
        CommandSpec(
            name="no passive-interface", mode=process, pattern=("no", "p"),
            argument="TYPE/NUM", argument_max=2, multi_validator=validate_interface_tokens,
        ),
        CommandSpec(
            name="default-information originate", mode=process, pattern=("d", "o"),
            argument="[always]", argument_min=0, argument_validator=validate_always,
            description="Pass on the default route",
        ),
        CommandSpec(
            name="no default-information originate", mode=process, pattern=("no", "d", "o"),
            argument="[always]", argument_min=0, argument_validator=validate_always,
        ),
        CommandSpec(
            name="ip ospf cost", mode=interface, pattern=("ip", "o", "c"), argument="COST",
            argument_validator=_number(1, 65535, "cost"),
            description="Cost of sending from here",
        ),
        CommandSpec(
            name="no ip ospf cost", mode=interface, pattern=("no", "ip", "o", "c"),
            argument="[COST]", argument_min=0,
        ),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs += [
            CommandSpec(
                name="show ip ospf neighbor", mode=mode, pattern=("sh", "ip", "o", "n"),
                description="Show the OSPF neighbours",
            ),
            CommandSpec(
                name="show ip ospf interface brief", mode=mode,
                pattern=("sh", "ip", "o", "i", "b"),
                description="Show where OSPF runs, with areas and costs",
            ),
            CommandSpec(
                name="show ip protocols", mode=mode, pattern=("sh", "ip", "p"),
                description="Show the OSPF settings",
            ),
        ]
    return specs


__all__ = [
    "OspfConfigMixin",
    "config_lines",
    "ospf_specs",
    "show_ip_protocols",
    "show_ospf_interface_brief",
    "show_ospf_neighbor",
]
