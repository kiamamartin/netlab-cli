"""Stage-4 configuration command handlers.

Each mixin is bound to a :class:`~netlab.ios.machine.CliSession` by
``machine.py``; handlers mutate the authoritative network state through the
domain models only. Registration is device-type gated so commands that do not
exist on a device type are plain invalid input there, mirroring real IOS.

Decision records (architecture review §B):

- **B6** — ``switchport access vlan <id>`` on a missing VLAN auto-creates it,
  mirroring real IOS; the deterministic grader decides whether that was wanted.
- **B9** — end hosts use the minimal IOS-like surface ``ip address A B`` and
  ``ip default-gateway A`` from EXEC, mirroring Packet Tracer's IP
  Configuration desktop utility.
"""

from __future__ import annotations

from functools import partial
from ipaddress import IPv4Address, IPv4Network, ip_network
from typing import TYPE_CHECKING, NamedTuple

from netlab.core.enums import DeviceType, SwitchportMode, TrunkEncapsulation
from netlab.core.errors import (
    InvalidOperationError,
    InvalidVlanIdError,
)
from netlab.devices.acl import AccessList, AclEntry, AclKind
from netlab.devices.interface import (
    ALL_VLANS,
    Interface,
    parse_vlan_list,
    validate_vlan_id,
)
from netlab.devices.router import StaticRoute
from netlab.network.dhcp import release_address

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession
    from netlab.ios.parser import CommandRegistry


_MASK_PREFIXES = {
    (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF: prefix for prefix in range(33)
}

# --- Argument validators (module level: CommandSpec requires callables) ---------


def _strip_leading_no(tokens: list[str]) -> list[str]:
    return tokens[1:] if tokens and tokens[0].lower() == "no" else tokens


def validate_ip_address_mask(tokens: list[str]) -> tuple[str, int]:
    """Validate ``A.B.C.D M.M.M.M`` (or ``A.B.C.D /prefix``); returns (addr, prefix)."""
    from netlab.ios.parser import ArgumentError

    if len(tokens) != 2:
        raise ValueError("expected an address and a mask")
    address, mask_text = tokens
    IPv4Address(address)  # raises on malformed addresses
    prefix = _parse_mask(mask_text)
    if prefix == 0:
        raise ArgumentError(f"invalid mask {mask_text!r}", index=1)
    return address, prefix


def _parse_mask(text: str) -> int:
    """Prefix length of ``M.M.M.M`` or ``/prefix``, always the second argument."""
    from netlab.ios.parser import ArgumentError

    try:
        if text.startswith("/"):
            prefix = int(text[1:])
        else:
            # Not ip_network(): it also accepts wildcard masks like 0.0.0.255.
            prefix = _MASK_PREFIXES[int(IPv4Address(text))]
    except (KeyError, ValueError) as exc:
        raise ArgumentError(f"invalid mask {text!r}", index=1) from exc
    if not 0 <= prefix <= 32:
        raise ArgumentError(f"invalid mask {text!r}", index=1)
    return prefix


class RouteArgument(NamedTuple):
    """A parsed ``ip route``; ``next_hop`` is an interface name if one was given."""

    address: str
    prefix: int
    next_hop: IPv4Address | str | None
    distance: int | None


def validate_route_argument(tokens: list[str]) -> RouteArgument:
    """Validate ``A.B.C.D MASK NEXT-HOP [DISTANCE]``."""
    from netlab.ios.parser import ArgumentError

    if len(tokens) < 3:
        raise ArgumentError("missing next hop", index=len(tokens))
    return validate_no_route_argument(tokens)


def validate_no_route_argument(tokens: list[str]) -> RouteArgument:
    """Like ``ip route``, but ``no`` may leave out the next hop."""
    from netlab.devices.interface import canonical_interface_name
    from netlab.ios.parser import ArgumentError

    IPv4Address(tokens[0])  # raises on malformed addresses
    prefix = _parse_mask(tokens[1])
    next_hop: IPv4Address | str | None = None
    distance: int | None = None
    if len(tokens) > 2:
        try:
            if tokens[2][0].isalpha():
                next_hop = canonical_interface_name(tokens[2])
            else:
                next_hop = IPv4Address(tokens[2])
        except Exception as exc:
            raise ArgumentError(f"invalid next hop {tokens[2]!r}", index=2) from exc
    if len(tokens) > 3:
        if not (tokens[3].isdecimal() and 1 <= int(tokens[3]) <= 255):
            raise ArgumentError("the distance must be 1-255", index=3)
        distance = int(tokens[3])
    return RouteArgument(tokens[0], prefix, next_hop, distance)


def require_host_address(address: str, prefix: int) -> None:
    """Reject addresses no interface can use, saying why.

    A /31 has no network or broadcast address (RFC 3021), and neither does a
    /32.
    """
    ip = IPv4Address(address)
    if ip.is_multicast or ip.is_reserved or ip.is_loopback or int(ip) >> 24 == 0:
        raise InvalidOperationError(f"Not a valid host address - {address}")
    network = ip_network(f"{address}/{prefix}", strict=False)
    if prefix >= 31:
        return
    for special, name in (
        (network.network_address, "network"),
        (network.broadcast_address, "broadcast"),
    ):
        if ip == special:
            raise InvalidOperationError(
                f"Bad mask /{prefix} for address {address}: that is the {name} address."
            )


def validate_switchport_mode(value: str) -> SwitchportMode:
    if value.lower() == "access":
        return SwitchportMode.ACCESS
    if value.lower() == "trunk":
        return SwitchportMode.TRUNK
    raise ValueError(f"unknown switchport mode {value!r}")


def validate_access_vlan(value: str) -> int:
    try:
        return validate_vlan_id(int(value))
    except ValueError as exc:
        if isinstance(exc, InvalidVlanIdError):
            raise
        raise ValueError(f"invalid VLAN id {value!r}") from exc


def validate_allowed_vlan_argument(tokens: list[str]) -> object:
    """Validate ``switchport trunk allowed vlan`` argument forms.

    ``no``-prefixed forms arrive stripped; remaining tokens are one of:
    ``all`` | ``except LIST`` | ``add LIST`` | ``remove LIST`` | ``LIST``.
    """
    if not tokens:
        raise ValueError("missing VLAN list")
    verb = tokens[0].lower()
    if verb == "all":
        return ("all", frozenset())
    if verb in ("add", "remove"):
        if len(tokens) != 2:
            raise ValueError(f"expected a VLAN list after {verb!r}")
        return (verb, parse_vlan_list(tokens[1]))
    if verb == "except":
        if len(tokens) != 2:
            raise ValueError("expected a VLAN list after 'except'")
        return ("except", parse_vlan_list(tokens[1]))
    return ("set", parse_vlan_list(" ".join(tokens)))


def validate_encapsulation_argument(tokens: list[str]) -> int:
    """Validate ``dot1q <vlan>``; returns the VLAN id."""
    if len(tokens) != 2 or tokens[0].lower() != "dot1q":
        raise ValueError("expected 'dot1q <vlan>'")
    try:
        return validate_vlan_id(int(tokens[1]))
    except InvalidVlanIdError:
        raise
    except ValueError as exc:
        raise ValueError(f"invalid VLAN id {tokens[1]!r}") from exc


def validate_trunk_encapsulation_argument(value: str) -> TrunkEncapsulation:
    """Validate ``switchport trunk encapsulation <kind>`` (case-insensitive)."""
    try:
        return TrunkEncapsulation(value.lower())
    except ValueError as exc:
        raise ValueError(
            f"unknown encapsulation {value!r} "
            f"(expected one of: {', '.join(e.value for e in TrunkEncapsulation)})"
        ) from exc


def validate_hints_flag(value: str) -> bool:
    """Validate the only option of ``assess``/``submit``."""
    if value.lower() != "--hints":
        raise ValueError(f"unknown option {value!r}")
    return True


def validate_telnet_argument(tokens: list[str]) -> tuple[IPv4Address, int]:
    """Validate ``A.B.C.D [PORT]``; the port is a number or an IOS name."""
    from netlab.devices.acl import PORT_NAMES
    from netlab.ios.parser import ArgumentError

    address = IPv4Address(tokens[0])
    text = tokens[1].lower() if len(tokens) > 1 else "telnet"
    port = PORT_NAMES["tcp"].get(text)
    if port is None and text.isascii() and text.isdecimal():
        port = int(text)
    if port is None or not 1 <= port <= 65535:
        raise ArgumentError(f"unknown port {text!r}", index=1)
    return address, port


def validate_gateway_argument(value: str) -> IPv4Address:
    return IPv4Address(value)


# --- Shared mixin: interface-mode commands valid on any device -------------------


class DeviceConfigMixin:
    """Commands valid inside INTERFACE_CONFIG on any device type."""

    session: CliSession

    def _interface(self) -> Interface:
        return self.session.selected_interface()

    def cmd_description(self, text: object) -> str:
        self._interface().description = str(text)
        return ""

    def cmd_shutdown(self, _argument: object) -> str:
        self._interface().admin_enabled = False
        return ""

    def cmd_no_shutdown(self, _argument: object) -> str:
        self._interface().admin_enabled = True
        return ""

    def cmd_ip_address(self, argument: object) -> str:
        address, prefix = argument  # type: ignore[misc]
        require_host_address(address, prefix)
        self._interface().set_ip(address, prefix)
        return ""

    def cmd_no_ip_address(self, _argument: object) -> str:
        self._interface().clear_ip()
        return ""

    def cmd_encapsulation(self, vlan_id: object) -> str:
        interface = self._interface()
        if not interface.is_subinterface:
            raise InvalidOperationError(
                "encapsulation is only valid on subinterfaces"
            )
        interface.encapsulation_vlan = int(vlan_id)  # type: ignore[arg-type]
        return ""


# --- Switch-only mixin -----------------------------------------------------------


class SwitchConfigMixin:
    """Commands valid only on switches (VLAN and switchport configuration)."""

    session: CliSession

    def _interface(self) -> Interface:
        return self.session.selected_interface()

    def cmd_switchport_mode(self, mode: object) -> str:
        self._interface().switchport_mode = mode  # type: ignore[assignment]
        return ""

    def cmd_switchport_access_vlan(self, vlan_id: object) -> str:
        vlan = int(vlan_id)  # type: ignore[arg-type]
        switch = self.session.require_switch()
        if vlan not in switch.vlans:
            # Decision B6: mirror real IOS and auto-create the missing VLAN.
            switch.create_vlan(vlan)
        # NOTE: this does NOT set the switchport mode — 'switchport mode
        # access' is a separate command, and grading checks both independently.
        self._interface().access_vlan = vlan
        return ""

    def cmd_switchport_trunk_allowed(self, argument: object) -> str:
        verb, vlans = argument  # type: ignore[misc]
        interface = self._interface()
        current = set(interface.allowed_vlans)
        if verb == "all":
            interface.allowed_vlans = set(range(1, 4095))
        elif verb == "set":
            interface.allowed_vlans = set(vlans)
        elif verb == "add":
            interface.allowed_vlans = current | set(vlans)
        elif verb == "remove":
            interface.allowed_vlans = current - set(vlans)
        elif verb == "except":
            interface.allowed_vlans = set(range(1, 4095)) - set(vlans)
        return ""

    def cmd_switchport_trunk_encapsulation(self, encapsulation: object) -> str:
        self._interface().trunk_encapsulation = encapsulation  # type: ignore[assignment]
        return ""

    def cmd_switchport_trunk_native(self, vlan_id: object) -> str:
        vlan = int(vlan_id)  # type: ignore[arg-type]
        switch = self.session.require_switch()
        if vlan not in switch.vlans:
            switch.create_vlan(vlan)
        self._interface().native_vlan = vlan
        return ""

    # ``no`` forms restore the default; IOS ignores a repeated value.

    def cmd_no_switchport_mode(self, _argument: object) -> str:
        self._interface().switchport_mode = SwitchportMode.NONE
        return ""

    def cmd_no_switchport_access_vlan(self, _argument: object) -> str:
        self._interface().access_vlan = 1
        return ""

    def cmd_no_switchport_trunk_allowed(self, _argument: object) -> str:
        self._interface().allowed_vlans = set(ALL_VLANS)
        return ""

    def cmd_no_switchport_trunk_encapsulation(self, _argument: object) -> str:
        self._interface().trunk_encapsulation = TrunkEncapsulation.NEGOTIATE
        return ""

    def cmd_no_switchport_trunk_native(self, _argument: object) -> str:
        self._interface().native_vlan = 1
        return ""


# --- End-host mixin (decision B9) -------------------------------------------------


class HostConfigMixin:
    """Minimal IOS-like host addressing surface for PCs and servers.

    Mirrors Packet Tracer's IP Configuration utility rather than a full
    router CLI: ``ip address A.B.C.D M.M.M.D`` and ``ip default-gateway A.B.C.D``
    from EXEC context.
    """

    session: CliSession

    def cmd_host_ip_address(self, argument: object) -> str:
        if argument is None:
            return self.session.request_host_address()
        address, prefix = argument  # type: ignore[misc]
        require_host_address(address, prefix)
        interface = self.session.default_host_interface()
        release_address(self.session.state, self.session.require_host())
        interface.set_ip(address, prefix)
        return ""

    def cmd_host_no_ip_address(self, _argument: object) -> str:
        self.session.default_host_interface().clear_ip()
        release_address(self.session.state, self.session.require_host())
        return ""

    def cmd_host_gateway(self, address: object) -> str:
        host = self.session.require_host()
        if host.uses_dhcp:
            raise InvalidOperationError(
                "The gateway comes from DHCP; configure a static address first"
            )
        host.default_gateway = address  # type: ignore[assignment]
        return ""


# --- Router-only mixin -----------------------------------------------------------


class RouterConfigMixin:
    """Static routes and access lists."""

    session: CliSession

    def cmd_ip_route(self, argument: object) -> str:
        network, next_hop, distance = self._route(argument)
        assert next_hop is not None  # required by the validator
        require_host_address(str(next_hop), 32)
        router = self.session.require_router()
        if any(i.ip_address == next_hop for i in router.interfaces.values()):
            raise InvalidOperationError("Invalid next hop address (it's this router)")
        router.add_static_route(
            StaticRoute(network=network, next_hop=next_hop, distance=distance or 1)
        )
        return ""

    def cmd_no_ip_route(self, argument: object) -> str:
        if not self.session.require_router().remove_static_routes(*self._route(argument)):
            raise InvalidOperationError("No matching route to delete")
        return ""

    def cmd_access_list(self, argument: object) -> str:
        name, entry = argument  # type: ignore[misc]
        self._add_entry(name, entry)
        return ""

    def cmd_no_access_list(self, name: object) -> str:
        device = self.session.require_managed()
        lists = dict(device.access_lists)
        lists.pop(str(name), None)  # IOS says nothing when there is no such list
        device.access_lists = lists
        return ""

    def cmd_no_ip_access_list(self, argument: object) -> str:
        kind, name = argument  # type: ignore[misc]
        self._require_kind(name, kind)
        return self.cmd_no_access_list(name)

    def open_access_list(self, kind: AclKind, name: str) -> None:
        """Create the list if needed, for ``ip access-list``."""
        self._require_kind(name, kind)
        self._store(self._list(name, kind))

    def cmd_acl_entry(self, entry: object) -> str:
        assert isinstance(entry, AclEntry)
        self._add_entry(str(self.session.context), entry)
        return ""

    def cmd_no_acl_entry(self, which: object) -> str:
        access_list = self._list(str(self.session.context), "standard")
        self._store(access_list.removing(which))  # type: ignore[arg-type]
        return ""

    def cmd_ip_access_group(self, argument: object) -> str:
        name, direction = argument  # type: ignore[misc]
        setattr(self.session.selected_interface(), f"access_group_{direction}", name)
        return ""

    def cmd_no_ip_access_group(self, argument: object) -> str:
        name, direction = argument  # type: ignore[misc]
        interface = self.session.selected_interface()
        if getattr(interface, f"access_group_{direction}") == name:
            setattr(interface, f"access_group_{direction}", None)
        return ""

    def _list(self, name: str, kind: AclKind) -> AccessList:
        lists = self.session.require_managed().access_lists
        return lists.get(name) or AccessList(name=name, kind=kind)

    def _require_kind(self, name: str, kind: AclKind) -> None:
        existing = self._list(name, kind).kind
        if existing != kind:
            raise InvalidOperationError(f"{name} is already {_article(existing)} access list")

    def _add_entry(self, name: str, entry: AclEntry) -> None:
        from netlab.devices.acl import numbered_kind

        # In a list's own mode it always exists, so the fallback is never used.
        kind = numbered_kind(name) or "standard"
        self._store(self._list(name, kind).adding(entry))

    def _store(self, access_list: AccessList) -> None:
        device = self.session.require_managed()
        device.access_lists = {**device.access_lists, access_list.name: access_list}

    @staticmethod
    def _route(argument: object) -> tuple[IPv4Network, IPv4Address | None, int | None]:
        assert isinstance(argument, RouteArgument)
        if isinstance(argument.next_hop, str):
            # An Ethernet exit interface only works through proxy ARP.
            raise InvalidOperationError(
                "Routes to an exit interface are not supported; give the next-hop address"
            )
        try:
            network = IPv4Network((argument.address, argument.prefix))
        except ValueError as exc:
            raise InvalidOperationError("Inconsistent address and mask") from exc
        return network, argument.next_hop, argument.distance


def _article(kind: AclKind) -> str:
    return f"an {kind}" if kind == "extended" else f"a {kind}"


# --- Registration -----------------------------------------------------------------


def interface_config_specs() -> list:
    """CommandSpecs registered in INTERFACE_CONFIG on every device."""
    from netlab.core.enums import ConfigMode
    from netlab.ios.parser import CommandSpec

    mode = ConfigMode.INTERFACE_CONFIG
    return [
        CommandSpec(name="description", mode=mode, argument="TEXT", free_text=True),
        CommandSpec(name="shutdown", mode=mode, pattern=("sh",)),
        CommandSpec(name="no shutdown", mode=mode, pattern=("no", "sh")),
        CommandSpec(
            name="ip address",
            mode=mode,
            pattern=("ip", "a"),
            argument="A.B.C.D MASK",
            argument_min=2,
            argument_max=2,
            multi_validator=validate_ip_address_mask,
        ),
        CommandSpec(name="no ip address", mode=mode, pattern=("no", "ip", "a")),
        CommandSpec(
            name="encapsulation",
            mode=mode,
            pattern=("en",),
            argument="DOT1Q VLAN",
            argument_min=2,
            argument_max=2,
            multi_validator=validate_encapsulation_argument,
        ),
    ]


def switch_specs() -> list:
    """CommandSpecs registered only on switches (stage 2-4 switch surface)."""
    from netlab.core.enums import ConfigMode
    from netlab.ios.parser import CommandSpec, validate_vlan_id_argument

    return [
        CommandSpec(
            name="switchport mode",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("switchport", "m"),
            argument="access|trunk",
            argument_validator=validate_switchport_mode,
        ),
        CommandSpec(
            name="switchport access vlan",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("switchport", "a", "vl"),
            argument="VLAN_ID",
            argument_validator=validate_access_vlan,
        ),
        CommandSpec(
            name="switchport trunk allowed vlan",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("switchport", "trunk", "al"),
            argument="VLAN_LIST",
            argument_min=1,
            argument_max=4,
            multi_validator=validate_allowed_vlan_argument,
        ),
        CommandSpec(
            name="switchport trunk encapsulation",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("switchport", "trunk", "e"),
            argument="dot1q|isl|negotiate",
            argument_validator=validate_trunk_encapsulation_argument,
        ),
        CommandSpec(
            name="switchport trunk native vlan",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("switchport", "trunk", "na"),
            argument="VLAN_ID",
            argument_validator=validate_access_vlan,
        ),
        CommandSpec(
            name="no switchport mode",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("no", "switchport", "m"),
            argument="access|trunk",
            argument_min=0,
            argument_validator=validate_switchport_mode,
        ),
        CommandSpec(
            name="no switchport access vlan",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("no", "switchport", "a", "vl"),
            argument="VLAN_ID",
            argument_min=0,
            argument_validator=validate_access_vlan,
        ),
        CommandSpec(
            name="no switchport trunk allowed vlan",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("no", "switchport", "trunk", "al"),
        ),
        CommandSpec(
            name="no switchport trunk encapsulation",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("no", "switchport", "trunk", "e"),
        ),
        CommandSpec(
            name="no switchport trunk native vlan",
            mode=ConfigMode.INTERFACE_CONFIG,
            pattern=("no", "switchport", "trunk", "na"),
            argument="VLAN_ID",
            argument_min=0,
            argument_validator=validate_access_vlan,
        ),
        CommandSpec(
            name="no vlan",
            mode=ConfigMode.GLOBAL_CONFIG,
            pattern=("no", "vl"),
            argument="VLAN_ID",
            argument_validator=validate_vlan_id_argument,
        ),
        CommandSpec(
            name="vlan",
            mode=ConfigMode.GLOBAL_CONFIG,
            pattern=("vl",),
            argument="VLAN_ID",
            argument_validator=validate_vlan_id_argument,
        ),
        CommandSpec(
            name="name",
            mode=ConfigMode.VLAN_CONFIG,
            pattern=("na",),
            argument="NAME",
            free_text=True,
        ),
    ]


def acl_specs(*, interfaces: bool = True) -> list:
    """CommandSpecs for access lists: global, in a list, and on an interface.

    A switch has lists only for ``access-class``: ``interfaces=False`` leaves
    out ``ip access-group``.
    """
    from netlab.core.enums import ConfigMode
    from netlab.ios import acl
    from netlab.ios.parser import CommandSpec

    longest = 60  # tokens; only remarks come near it
    specs = [
        CommandSpec(
            name="access-list", mode=ConfigMode.GLOBAL_CONFIG, pattern=("ac",),
            argument="NUMBER permit|deny|remark ...", argument_max=longest,
            multi_validator=acl.parse_numbered, description="Add an access list entry",
        ),
        CommandSpec(
            name="no access-list", mode=ConfigMode.GLOBAL_CONFIG, pattern=("no", "ac"),
            argument="NUMBER", argument_validator=acl.parse_number,
            description="Delete a whole access list",
        ),
        CommandSpec(
            name="ip access-list", mode=ConfigMode.GLOBAL_CONFIG, pattern=("ip", "ac"),
            argument="standard|extended NAME", argument_max=2,
            multi_validator=acl.parse_list, description="Edit a named access list",
        ),
        CommandSpec(
            name="no ip access-list", mode=ConfigMode.GLOBAL_CONFIG,
            pattern=("no", "ip", "ac"), argument="standard|extended NAME", argument_max=2,
            multi_validator=acl.parse_list, description="Delete a whole access list",
        ),
    ]
    for prefix in ("", "no ") if interfaces else ():
        specs.append(
            CommandSpec(
                name=f"{prefix}ip access-group", mode=ConfigMode.INTERFACE_CONFIG,
                pattern=(*prefix.split(), "ip", "ac"), argument="NAME in|out", argument_max=2,
                multi_validator=acl.parse_group,
            )
        )
    modes: list[tuple[ConfigMode, AclKind]] = [
        (ConfigMode.STANDARD_ACL_CONFIG, "standard"),
        (ConfigMode.EXTENDED_ACL_CONFIG, "extended"),
    ]
    for mode, kind in modes:
        for action in ("permit", "deny", "remark"):
            specs.append(
                CommandSpec(
                    name=action, mode=mode, pattern=(action[0],), argument="...",
                    argument_max=longest,
                    multi_validator=partial(_entry_after, action, kind),
                    description="Put a number in front to choose the position"
                    if action == "permit"
                    else "",
                )
            )
        specs.append(
            CommandSpec(
                name="no", mode=mode, argument="NUMBER|ENTRY", argument_max=longest,
                multi_validator=partial(acl.parse_removal, kind=kind),
                description="Remove an entry",
            )
        )
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        for name, pattern in (
            ("show access-lists", ("sh", "ac")),
            ("show ip access-lists", ("sh", "ip", "a")),
        ):
            specs.append(
                CommandSpec(
                    name=name, mode=mode, pattern=pattern, argument="[NAME]", argument_min=0,
                    argument_validator=acl.parse_name, description="Show access lists",
                )
            )
    return specs


def _entry_after(action: str, kind: AclKind, tokens: list[str]) -> AclEntry:
    """Parse an entry whose first word was the command itself."""
    from netlab.ios.acl import parse_entry
    from netlab.ios.parser import ArgumentError

    try:
        return parse_entry([action, *tokens], kind)
    except ArgumentError as exc:
        raise ArgumentError(str(exc), index=exc.index - 1) from exc


def router_specs() -> list:
    """CommandSpecs registered only on routers."""
    from netlab.core.enums import ConfigMode
    from netlab.ios.parser import CommandSpec

    return [
        *acl_specs(),
        CommandSpec(
            name="ip route",
            mode=ConfigMode.GLOBAL_CONFIG,
            pattern=("ip", "ro"),
            argument="NETWORK MASK NEXT-HOP [DISTANCE]",
            argument_min=3,
            argument_max=4,
            multi_validator=validate_route_argument,
            description="Add a static route",
        ),
        CommandSpec(
            name="no ip route",
            mode=ConfigMode.GLOBAL_CONFIG,
            pattern=("no", "ip", "ro"),
            argument="NETWORK MASK [NEXT-HOP [DISTANCE]]",
            argument_min=2,
            argument_max=4,
            multi_validator=validate_no_route_argument,
            description="Remove a static route",
        ),
        *(
            CommandSpec(
                name="show ip route",
                mode=mode,
                pattern=("sh", "ip", "r"),
                description="Show the routing table",
            )
            for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC)
        ),
    ]


def host_specs() -> list:
    """CommandSpecs registered only on end hosts (decision B9).

    Host addressing mirrors Packet Tracer's IP Configuration utility, which is
    not mode-based, so the commands are available in both EXEC modes.
    """
    from netlab.core.enums import ConfigMode
    from netlab.ios.dhcp import validate_host_address
    from netlab.ios.parser import CommandSpec

    specs: list = []
    for exec_mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.extend(
            [
                CommandSpec(
                    name="ip address",
                    mode=exec_mode,
                    pattern=("ip", "a"),
                    argument="A.B.C.D MASK|dhcp",
                    argument_max=2,
                    multi_validator=validate_host_address,
                    description="Set the address, or ask for one by DHCP",
                ),
                CommandSpec(
                    name="no ip address", mode=exec_mode, pattern=("no", "ip", "a")
                ),
                CommandSpec(
                    name="ip default-gateway",
                    mode=exec_mode,
                    pattern=("ip", "default-gateway"),
                    argument="A.B.C.D",
                    argument_validator=validate_gateway_argument,
                ),
            ]
        )
    return specs


def show_specs() -> list:
    """``show`` and ``ping``, available to every device in both EXEC modes."""
    from netlab.core.enums import ConfigMode
    from netlab.ios.ipv6 import validate_ping_target
    from netlab.ios.parser import CommandSpec, validate_interface_tokens

    specs: list = []
    for exec_mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.extend(
            [
                CommandSpec(
                    name="show interfaces",
                    mode=exec_mode,
                    pattern=("sh", "in"),
                    argument="[TYPE/NUM]",
                    argument_min=0,
                    argument_max=2,
                    multi_validator=validate_interface_tokens,
                ),
                CommandSpec(
                    name="show vlan brief", mode=exec_mode, pattern=("sh", "vl", "b")
                ),
                CommandSpec(
                    name="show interfaces trunk",
                    mode=exec_mode,
                    pattern=("sh", "in", "t"),
                ),
                CommandSpec(
                    name="show ip interface brief",
                    mode=exec_mode,
                    pattern=("sh", "ip", "i", "b"),
                ),
                CommandSpec(
                    name="ping",
                    mode=exec_mode,
                    pattern=("pi",),
                    argument="A.B.C.D|X:X::X",
                    argument_max=2,
                    multi_validator=validate_ping_target,
                    description="Test whether an address answers",
                ),
                CommandSpec(
                    name="telnet",
                    mode=exec_mode,
                    pattern=("te",),
                    argument="A.B.C.D [PORT]",
                    argument_max=2,
                    multi_validator=validate_telnet_argument,
                    description="Test whether a TCP port answers (default 23)",
                ),
                CommandSpec(name="show running-config", mode=exec_mode, pattern=("sh", "ru")),
                CommandSpec(name="show startup-config", mode=exec_mode, pattern=("sh", "st")),
            ]
        )
    specs.append(
        CommandSpec(
            name="copy running-config startup-config",
            mode=ConfigMode.PRIVILEGED_EXEC,
            pattern=("cop", "ru", "st"),
        )
    )
    # Assessment commands (doc §55): run from privileged EXEC like `copy`.
    specs.append(
        CommandSpec(
            name="assess",
            mode=ConfigMode.PRIVILEGED_EXEC,
            pattern=("ass",),
            argument="[--hints]",
            argument_min=0,
            argument_validator=validate_hints_flag,
            description="Grade the lab and show the assessment",
        )
    )
    specs.append(
        CommandSpec(
            name="submit",
            mode=ConfigMode.PRIVILEGED_EXEC,
            pattern=("sub",),
            argument="[--hints]",
            argument_min=0,
            argument_validator=validate_hints_flag,
            description="Submit the lab for grading (alias of assess)",
        )
    )
    return specs


def base_specs(device_type: DeviceType | None) -> list:
    """Transition and structural commands, gated by device type.

    ``None`` registers everything (used by tests and tooling).
    """
    from netlab.core.enums import ConfigMode
    from netlab.ios.dhcp import dhcp_host_specs, dhcp_router_specs
    from netlab.ios.etherchannel import etherchannel_specs
    from netlab.ios.nat import nat_specs
    from netlab.ios.ospf import ospf_specs
    from netlab.ios.parser import (
        CommandSpec,
        validate_hostname_argument,
        validate_interface_tokens,
    )
    from netlab.ios.port_security import port_security_specs
    from netlab.ios.stp import stp_specs

    specs: list = []

    specs.append(CommandSpec(name="enable", mode=ConfigMode.USER_EXEC, pattern=("e",),
                             description="Enter privileged EXEC mode"))
    specs.append(CommandSpec(name="exit", mode=ConfigMode.USER_EXEC, pattern=("e",),
                             description="End the session"))
    specs.append(CommandSpec(name="help", mode=ConfigMode.USER_EXEC, pattern=("h",),
                             description="List available commands"))
    specs.append(CommandSpec(name="?", mode=ConfigMode.USER_EXEC,
                             description="List available commands"))

    specs.append(CommandSpec(name="disable", mode=ConfigMode.PRIVILEGED_EXEC, pattern=("dis",),
                             description="Return to user EXEC mode"))
    specs.append(CommandSpec(name="configure terminal", mode=ConfigMode.PRIVILEGED_EXEC,
                             pattern=("conf", "t"),
                             description="Enter global configuration mode"))
    specs.append(CommandSpec(name="exit", mode=ConfigMode.PRIVILEGED_EXEC, pattern=("e",),
                             description="Return to user EXEC mode"))
    specs.append(CommandSpec(name="help", mode=ConfigMode.PRIVILEGED_EXEC, pattern=("h",),
                             description="List available commands"))
    specs.append(CommandSpec(name="?", mode=ConfigMode.PRIVILEGED_EXEC,
                             description="List available commands"))

    from netlab.ios import ipv6
    from netlab.ios.arp_inspection import arp_inspection_specs
    from netlab.ios.dhcp_snooping import dhcp_snooping_specs
    from netlab.ios.discovery import discovery_specs
    from netlab.ios.hsrp import hsrp_specs
    from netlab.ios.management import management_specs, ssh_client_specs
    from netlab.ios.monitoring import monitoring_specs

    router = device_type is None or device_type is DeviceType.ROUTER
    managed = router or device_type is DeviceType.SWITCH
    config_modes = [ConfigMode.GLOBAL_CONFIG, ConfigMode.INTERFACE_CONFIG, ConfigMode.VLAN_CONFIG]
    if managed:
        config_modes += [
            ConfigMode.LINE_CONFIG,
            ConfigMode.STANDARD_ACL_CONFIG,
            ConfigMode.EXTENDED_ACL_CONFIG,
        ]
    if router:
        config_modes += [
            ConfigMode.DHCP_CONFIG,
            ConfigMode.ROUTER_CONFIG,
        ]
    for mode in config_modes:
        specs.append(CommandSpec(name="exit", mode=mode, pattern=("e",),
                                 description="Leave this mode"))
        specs.append(CommandSpec(name="end", mode=mode, pattern=("e",),
                                 description="Return to privileged EXEC mode"))
        specs.append(CommandSpec(name="help", mode=mode, pattern=("h",),
                                 description="List available commands"))
        specs.append(CommandSpec(name="?", mode=mode,
                                 description="List available commands"))

    # Not an IOS command: it stands for moving the console cable, so it works
    # from every mode.
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC, *config_modes):
        specs.append(CommandSpec(name="connect", mode=mode, pattern=("conn",),
                                 argument="DEVICE", argument_min=0,
                                 description="Move to another device (alone: list them)"))

    specs.append(CommandSpec(name="hostname", mode=ConfigMode.GLOBAL_CONFIG,
                             pattern=("host",), argument="WORD",
                             argument_validator=validate_hostname_argument,
                             description="Set the device hostname"))
    specs.append(CommandSpec(name="interface", mode=ConfigMode.GLOBAL_CONFIG,
                             pattern=("int",), argument="TYPE/NUM|range LIST",
                             argument_max=24,
                             multi_validator=validate_interface_tokens,
                             description="Enter interface configuration mode"))

    if managed:
        specs.extend(management_specs())
        specs.extend(discovery_specs())
        specs.extend(monitoring_specs(switch=device_type is not DeviceType.ROUTER))
    specs.extend(ssh_client_specs())
    if device_type is None or device_type is DeviceType.SWITCH:
        specs.extend(switch_specs())
        specs.extend(stp_specs())
        specs.extend(etherchannel_specs())
        specs.extend(port_security_specs())
        specs.extend(dhcp_snooping_specs())
        specs.extend(arp_inspection_specs())
    if device_type is DeviceType.SWITCH:
        specs.extend(acl_specs(interfaces=False))
    if router:
        specs.extend(router_specs())
        specs.extend(dhcp_router_specs())
        specs.extend(ospf_specs())
        specs.extend(nat_specs())
        specs.extend(ipv6.router_specs())
        specs.extend(hsrp_specs())
    if device_type is None or device_type in (DeviceType.PC, DeviceType.SERVER):
        specs.extend(host_specs())
        specs.extend(dhcp_host_specs())
        specs.extend(ipv6.host_specs())
    specs.extend(show_specs())
    return specs


def build_registry(device_type: DeviceType | None = None) -> CommandRegistry:
    """Assemble the command registry for a device type (``None`` = all)."""
    from netlab.ios.parser import CommandRegistry

    registry = CommandRegistry()
    for spec in base_specs(device_type) + interface_config_specs():
        registry.register(spec)
    return registry


__all__ = [
    "DeviceConfigMixin",
    "HostConfigMixin",
    "RouterConfigMixin",
    "SwitchConfigMixin",
    "acl_specs",
    "build_registry",
    "host_specs",
    "interface_config_specs",
    "router_specs",
    "switch_specs",
]
