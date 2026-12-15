"""Address translation commands on routers, and their output."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.nat import NatPool, NatRule, NatStatic
from netlab.devices.router import Router
from netlab.ios.acl import parse_name
from netlab.ios.parser import ArgumentError, CommandSpec, validate_interface_tokens
from netlab.network.nat import translations
from netlab.network.state import NetworkState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession


# --- Arguments --------------------------------------------------------------------


def _address(tokens: list[str], index: int) -> IPv4Address:
    if index >= len(tokens):
        raise ArgumentError("missing address", index=len(tokens))
    try:
        return IPv4Address(tokens[index])
    except ValueError as exc:
        raise ArgumentError(str(exc), index=index) from exc


def _keyword(tokens: list[str], index: int, *words: str) -> str:
    """The word ``tokens[index]`` abbreviates."""
    if index >= len(tokens):
        raise ArgumentError(f"missing {' or '.join(words)}", index=len(tokens))
    token = tokens[index].lower()
    for word in words:
        if word.startswith(token):
            return word
    raise ArgumentError(f"expected {' or '.join(words)}", index=index)


def validate_static(tokens: list[str]) -> NatStatic:
    """``INSIDE OUTSIDE``."""
    return NatStatic(local=_address(tokens, 0), outside=_address(tokens, 1))


def validate_pool(tokens: list[str]) -> NatPool:
    """``NAME FIRST LAST netmask MASK`` or ``... prefix-length N``."""
    from netlab.ios.commands import _parse_mask

    first, last = _address(tokens, 1), _address(tokens, 2)
    kind = _keyword(tokens, 3, "netmask", "prefix-length")
    if len(tokens) < 5:
        raise ArgumentError("missing mask", index=len(tokens))
    try:
        if tokens[4].startswith("/"):
            raise ValueError("no slash here")
        prefix = _parse_mask(tokens[4] if kind == "netmask" else f"/{tokens[4]}")
        pool = NatPool(name=tokens[0], first=first, last=last, prefix=prefix)
    except ValueError as exc:
        raise ArgumentError("invalid mask", index=4) from exc
    return pool


def validate_rule(tokens: list[str]) -> NatRule:
    """``LIST pool NAME [overload]`` or ``LIST interface TYPE/NUM [overload]``."""
    try:
        access_list = parse_name(tokens[0])
    except ValueError as exc:
        raise ArgumentError(str(exc), index=0) from exc
    kind = _keyword(tokens, 1, "pool", "interface")
    rest = tokens[2:]
    overload = len(rest) > 1 and "overload".startswith(rest[-1].lower())
    if overload:
        rest = rest[:-1]
    if not rest:
        raise ArgumentError(f"missing {kind}", index=len(tokens))
    if kind == "pool":
        if len(rest) > 1:
            raise ArgumentError("unexpected input", index=3)
        return NatRule(access_list=access_list, pool=rest[0], overload=overload)
    if len(rest) > 2:
        raise ArgumentError("unexpected input", index=4)
    try:
        interface = validate_interface_tokens(rest)
    except ArgumentError as exc:
        raise ArgumentError(str(exc), index=2 + exc.index) from exc
    except Exception as exc:
        raise ArgumentError(str(exc), index=2) from exc
    # One address for everyone always means sharing it, as on IOS.
    return NatRule(access_list=access_list, interface=interface, overload=True)


def validate_everything(token: str) -> None:
    if token != "*":
        raise ValueError("only * is supported")


# --- Handlers ---------------------------------------------------------------------


class NatConfigMixin:
    """Inside and outside, static translations, pools and rules."""

    session: CliSession

    def cmd_nat_side_inside(self, _argument: object) -> str:
        self.session.selected_interface().nat = "inside"
        return ""

    def cmd_nat_side_outside(self, _argument: object) -> str:
        self.session.selected_interface().nat = "outside"
        return ""

    def cmd_no_nat_side_inside(self, _argument: object) -> str:
        return self._clear_side("inside")

    def cmd_no_nat_side_outside(self, _argument: object) -> str:
        return self._clear_side("outside")

    def _clear_side(self, side: str) -> str:
        interface = self.session.selected_interface()
        if interface.nat == side:
            interface.nat = None
        return ""

    def _change_nat(self, **values: object) -> str:
        router = self.session.require_router()
        router.nat = router.nat.model_copy(update=values)
        return ""

    def cmd_nat_static(self, argument: object) -> str:
        assert isinstance(argument, NatStatic)
        static = self.session.require_router().nat.static
        if argument in static:
            return ""
        for known in static:
            if argument.local == known.local or argument.outside == known.outside:
                raise InvalidOperationError(
                    f"A similar static entry ({known.local} -> {known.outside}) already exists"
                )
        return self._change_nat(static=(*static, argument))

    def cmd_no_nat_static(self, argument: object) -> str:
        static = self.session.require_router().nat.static
        if argument not in static:
            raise InvalidOperationError("Translation not found")
        return self._change_nat(static=tuple(s for s in static if s != argument))

    def cmd_nat_pool(self, argument: object) -> str:
        assert isinstance(argument, NatPool)
        if argument.last < argument.first:
            raise InvalidOperationError("The first address must not be above the last one")
        if argument.last not in IPv4Network((argument.first, argument.prefix), strict=False):
            raise InvalidOperationError("Start and end addresses are not on the same subnet")
        nat = self.session.require_router().nat
        kept = [pool for pool in nat.pools if pool.name != argument.name]
        return self._change_nat(pools=(*kept, argument))

    def cmd_no_nat_pool(self, name: object) -> str:
        nat = self.session.require_router().nat
        if nat.pool(str(name)) is None:
            raise InvalidOperationError(f"Pool {name} not found")
        if any(rule.pool == name for rule in nat.rules):
            raise InvalidOperationError(f"Pool {name} in use, cannot destroy")
        return self._change_nat(pools=tuple(p for p in nat.pools if p.name != name))

    def cmd_nat_rule(self, argument: object) -> str:
        assert isinstance(argument, NatRule)
        router = self.session.require_router()
        if argument.interface is not None:
            router.get_interface(argument.interface)
        # One rule per access list: entering another one replaces it.
        kept = [rule for rule in router.nat.rules if rule.access_list != argument.access_list]
        return self._change_nat(rules=(*kept, argument))

    def cmd_no_nat_rule(self, argument: object) -> str:
        rules = self.session.require_router().nat.rules
        if argument not in rules:
            raise InvalidOperationError("Dynamic mapping not found")
        return self._change_nat(rules=tuple(rule for rule in rules if rule != argument))

    def cmd_show_nat_translations(self, _argument: object) -> str:
        return show_nat_translations(self.session.state, self.session.require_router())

    def cmd_show_nat_statistics(self, _argument: object) -> str:
        return show_nat_statistics(self.session.state, self.session.require_router())

    def cmd_clear_nat(self, _argument: object) -> str:
        self.session.require_router().nat_flows = []
        return ""


# --- Text -------------------------------------------------------------------------


def show_nat_translations(state: NetworkState, router: Router) -> str:
    """Render ``show ip nat translations``.

    Static entries are always there; the others appear when ``ping`` or
    ``telnet`` sent something through the router.
    """
    rows = [("Pro", "Inside global", "Inside local", "Outside local", "Outside global")]
    for static in router.nat.static:
        rows.append(("---", str(static.outside), str(static.local), "---", "---"))
    for flow, outside, port in translations(state, router):
        remote = f"{flow.remote}:{port if flow.remote_port is None else flow.remote_port}"
        rows.append(
            (flow.protocol, f"{outside}:{port}", f"{flow.local}:{flow.local_port}", remote, remote)
        )
    return "\n".join(
        f"{protocol:<5}{''.join(f'{cell:<23}' for cell in cells)}".rstrip()
        for protocol, *cells in rows
    )


def show_nat_statistics(state: NetworkState, router: Router) -> str:
    """Render ``show ip nat statistics``, without the counters of a real router."""
    static, used = len(router.nat.static), len(translations(state, router))
    lines = [f"Total active translations: {static + used} ({static} static, {used} dynamic)"]
    for side in ("outside", "inside"):
        names = [n for n in router.interface_names if router.get_interface(n).nat == side]
        lines += [f"{side.capitalize()} interfaces:", f"  {', '.join(names) or 'none'}"]
    if router.nat.rules:
        lines.append("Dynamic mappings:")
    for rule in router.nat.rules:
        lines.append(f"  {_rule_text(rule)}")
        pool = router.nat.pool(rule.pool)
        if pool is not None:
            size = int(pool.last) - int(pool.first) + 1
            lines.append(f"    pool {pool.name}: {pool.first} to {pool.last}, {size} in total")
    return "\n".join(lines)


def _rule_text(rule: NatRule) -> str:
    where = f"pool {rule.pool}" if rule.pool is not None else f"interface {rule.interface}"
    return f"list {rule.access_list} {where}{' overload' if rule.overload else ''}"


def config_lines(router: Router) -> list[str]:
    """The global NAT lines as ``show running-config`` prints them."""
    lines = []
    for pool in router.nat.pools:
        mask = IPv4Network((0, pool.prefix)).netmask
        lines.append(f"ip nat pool {pool.name} {pool.first} {pool.last} netmask {mask}")
    lines.extend(f"ip nat inside source {_rule_text(rule)}" for rule in router.nat.rules)
    for static in router.nat.static:
        lines.append(f"ip nat inside source static {static.local} {static.outside}")
    return lines


# --- Registration -----------------------------------------------------------------


def nat_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on routers."""
    config, interface = ConfigMode.GLOBAL_CONFIG, ConfigMode.INTERFACE_CONFIG
    specs = []
    for side, about in (("inside", "private"), ("outside", "public")):
        short = side[0]
        specs += [
            CommandSpec(
                name=f"ip nat {side}", mode=interface, pattern=("ip", "n", short),
                description=f"This is the {about} side for address translation",
            ),
            CommandSpec(
                name=f"no ip nat {side}", mode=interface, pattern=("no", "ip", "n", short)
            ),
        ]
    for name, pattern, argument, count, validator, about in (
        ("ip nat inside source static", ("ip", "n", "i", "s", "s"), "INSIDE OUTSIDE", 2,
         validate_static, "Give one host its own outside address"),
        ("ip nat inside source list", ("ip", "n", "i", "s", "l"),
         "LIST pool NAME|interface TYPE/NUM [overload]", 5, validate_rule,
         "Translate what an access list permits"),
    ):
        specs += [
            CommandSpec(
                name=name, mode=config, pattern=pattern, argument=argument, argument_max=count,
                multi_validator=validator, description=about,
            ),
            CommandSpec(
                name=f"no {name}", mode=config, pattern=("no", *pattern), argument=argument,
                argument_max=count, multi_validator=validator,
            ),
        ]
    specs += [
        CommandSpec(
            name="ip nat pool", mode=config, pattern=("ip", "n", "p"),
            argument="NAME FIRST LAST netmask MASK", argument_max=5,
            multi_validator=validate_pool, description="Outside addresses to hand out",
        ),
        CommandSpec(
            name="no ip nat pool", mode=config, pattern=("no", "ip", "n", "p"), argument="NAME",
        ),
        CommandSpec(
            name="clear ip nat translation", mode=ConfigMode.PRIVILEGED_EXEC,
            pattern=("cl", "ip", "n", "t"), argument="*", argument_validator=validate_everything,
            description="Forget the translations in use",
        ),
    ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs += [
            CommandSpec(
                name="show ip nat translations", mode=mode, pattern=("sh", "ip", "n", "t"),
                description="Show which address became which",
            ),
            CommandSpec(
                name="show ip nat statistics", mode=mode, pattern=("sh", "ip", "n", "s"),
                description="Show the sides and rules of address translation",
            ),
        ]
    return specs


__all__ = [
    "NatConfigMixin",
    "config_lines",
    "nat_specs",
    "show_nat_statistics",
    "show_nat_translations",
]
