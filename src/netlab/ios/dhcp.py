"""DHCP commands: pools and relays on routers, and asking for an address on hosts."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network
from typing import TYPE_CHECKING

from netlab.core.enums import ConfigMode
from netlab.core.errors import InvalidOperationError
from netlab.devices.dhcp import DhcpExclusion, DhcpPool
from netlab.devices.host import Host
from netlab.devices.router import Router
from netlab.ios.parser import ArgumentError, CommandSpec
from netlab.network.dhcp import request_address

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.ios.machine import CliSession


# --- Arguments --------------------------------------------------------------------


def _addresses(tokens: list[str]) -> tuple[IPv4Address, ...]:
    for index, token in enumerate(tokens):
        try:
            IPv4Address(token)
        except ValueError as exc:
            raise ArgumentError(str(exc), index=index) from exc
    return tuple(IPv4Address(token) for token in tokens)


def validate_exclusion(tokens: list[str]) -> DhcpExclusion:
    """``A.B.C.D [A.B.C.D]``."""
    addresses = _addresses(tokens)
    return DhcpExclusion(first=addresses[0], last=addresses[-1])


def validate_pool_network(tokens: list[str]) -> IPv4Network:
    """``A.B.C.D [MASK|/prefix]``; without a mask the old address class decides."""
    from netlab.ios.commands import _parse_mask

    address = IPv4Address(tokens[0])
    if len(tokens) > 1:
        prefix = _parse_mask(tokens[1])
    else:
        first = int(address) >> 24
        prefix = 8 if first < 128 else 16 if first < 192 else 24
    if not 1 <= prefix <= 30:
        raise ArgumentError("no room for clients", index=1)
    return IPv4Network((address, prefix), strict=False)


def validate_host_address(tokens: list[str]) -> tuple[str, int] | None:
    """``dhcp`` (returned as ``None``) or ``A.B.C.D MASK``."""
    from netlab.ios.commands import validate_ip_address_mask

    if tokens[0].lower() == "dhcp":
        if len(tokens) > 1:
            raise ArgumentError("unexpected input", index=1)
        return None
    if len(tokens) == 1:
        IPv4Address(tokens[0])
        raise ArgumentError("missing mask", index=1)
    return validate_ip_address_mask(tokens)


def validate_clear(value: str) -> IPv4Address | None:
    """``*`` for every binding, or one address."""
    return None if value == "*" else IPv4Address(value)


# --- Handlers ---------------------------------------------------------------------


class DhcpConfigMixin:
    """DHCP server and relay configuration on routers."""

    session: CliSession

    def cmd_dhcp_excluded(self, argument: object) -> str:
        assert isinstance(argument, DhcpExclusion)
        if argument.last < argument.first:
            raise InvalidOperationError("The first address must not be above the last one")
        router = self.session.require_router()
        if argument not in router.dhcp_excluded:
            router.dhcp_excluded = [*router.dhcp_excluded, argument]
        return ""

    def cmd_no_dhcp_excluded(self, argument: object) -> str:
        router = self.session.require_router()
        if argument not in router.dhcp_excluded:
            raise InvalidOperationError("No matching excluded range to delete")
        router.dhcp_excluded = [e for e in router.dhcp_excluded if e != argument]
        return ""

    def open_dhcp_pool(self, name: str) -> None:
        """Create the pool if needed, for ``ip dhcp pool``."""
        router = self.session.require_router()
        if name not in router.dhcp_pools:
            router.dhcp_pools = {**router.dhcp_pools, name: DhcpPool(name=name)}

    def cmd_no_dhcp_pool(self, name: object) -> str:
        router = self.session.require_router()
        if name not in router.dhcp_pools:
            raise InvalidOperationError(f"There is no DHCP pool {name}")
        router.dhcp_pools = {k: pool for k, pool in router.dhcp_pools.items() if k != name}
        router.dhcp_bindings = [b for b in router.dhcp_bindings if b.pool != name]
        return ""

    def _change_pool(self, **values: object) -> str:
        router = self.session.require_router()
        name = str(self.session.context)
        pool = router.dhcp_pools[name].model_copy(update=values)
        router.dhcp_pools = {**router.dhcp_pools, name: pool}
        return ""

    def cmd_pool_network(self, network: object) -> str:
        return self._change_pool(network=network)

    def cmd_pool_router(self, address: object) -> str:
        return self._change_pool(default_router=address)

    def cmd_pool_dns(self, addresses: object) -> str:
        return self._change_pool(dns_servers=addresses)

    def cmd_pool_domain(self, name: object) -> str:
        return self._change_pool(domain_name=str(name))

    def cmd_no_pool_network(self, _argument: object) -> str:
        return self._change_pool(network=None)

    def cmd_no_pool_router(self, _argument: object) -> str:
        return self._change_pool(default_router=None)

    def cmd_no_pool_dns(self, _argument: object) -> str:
        return self._change_pool(dns_servers=())

    def cmd_no_pool_domain(self, _argument: object) -> str:
        return self._change_pool(domain_name=None)

    def cmd_helper_address(self, address: object) -> str:
        interface = self.session.selected_interface()
        if address not in interface.helper_addresses:
            interface.helper_addresses = [*interface.helper_addresses, address]
        return ""

    def cmd_no_helper_address(self, address: object) -> str:
        interface = self.session.selected_interface()
        interface.helper_addresses = [
            a for a in interface.helper_addresses if address is not None and a != address
        ]
        return ""

    def cmd_clear_dhcp_binding(self, address: object) -> str:
        """The client keeps using its address, as it does not notice."""
        router = self.session.require_router()
        router.dhcp_bindings = [
            b for b in router.dhcp_bindings if address is not None and b.address != address
        ]
        return ""

    def cmd_show_dhcp_binding(self, _argument: object) -> str:
        return show_dhcp_binding(self.session.require_router())


class DhcpClientMixin:
    """Asking for an address, on PCs and servers."""

    session: CliSession

    def request_host_address(self) -> str:
        host = self.session.require_host()
        interface = self.session.default_host_interface()
        if not request_address(self.session.state, host, interface):
            return "% DHCP request failed: no answer."
        return ipconfig(host)

    def cmd_ipconfig(self, _argument: object) -> str:
        from netlab.ios.ipv6 import ipconfig_lines

        host = self.session.require_host()
        return "\n".join([ipconfig(host), *ipconfig_lines(self.session.state, host)])


# --- Text -------------------------------------------------------------------------


def ipconfig(host: Host) -> str:
    """The host's own view of its settings, as Packet Tracer words it."""
    interface = next(iter(host.interfaces.values()), None)
    address = interface.ip_address if interface is not None else None
    network = interface.cidr if interface is not None else None
    mask = IPv4Network(network, strict=False).netmask if network else None
    rows = (
        ("Address from", "DHCP" if host.uses_dhcp else "manual configuration"),
        ("IP Address", address),
        ("Subnet Mask", mask),
        ("Default Gateway", host.default_gateway),
        ("DNS Server", host.dns_server),
        ("Physical Address", host.mac_address(interface.name) if interface else None),
    )
    return "\n".join(f"   {label + ' ':.<24}: {value or '0.0.0.0'}" for label, value in rows)


def show_dhcp_binding(router: Router) -> str:
    """Render ``show ip dhcp binding``.

    Clients are listed by name: the simulator has no hardware addresses, and
    leases do not expire.
    """
    lines = [f"{'IP address':<17}{'Client':<17}{'Pool':<17}Type"]
    for binding in sorted(router.dhcp_bindings, key=lambda b: b.address):
        lines.append(
            f"{str(binding.address):<17}{binding.client:<17}{binding.pool:<17}Automatic"
        )
    return "\n".join(lines)


def config_lines(router: Router) -> list[str]:
    """The server configuration as ``show running-config`` prints it."""
    lines: list[str] = []
    for excluded in router.dhcp_excluded:
        last = f" {excluded.last}" if excluded.last != excluded.first else ""
        lines.append(f"ip dhcp excluded-address {excluded.first}{last}")
    for pool in router.dhcp_pools.values():
        lines.append(f"ip dhcp pool {pool.name}")
        if pool.network is not None:
            lines.append(f" network {pool.network.network_address} {pool.network.netmask}")
        if pool.default_router is not None:
            lines.append(f" default-router {pool.default_router}")
        if pool.dns_servers:
            lines.append(" dns-server " + " ".join(str(a) for a in pool.dns_servers))
        if pool.domain_name is not None:
            lines.append(f" domain-name {pool.domain_name}")
    return lines


# --- Registration -----------------------------------------------------------------


def dhcp_router_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on routers."""
    config, pool = ConfigMode.GLOBAL_CONFIG, ConfigMode.DHCP_CONFIG
    interface = ConfigMode.INTERFACE_CONFIG
    specs = [
        CommandSpec(
            name="ip dhcp excluded-address", mode=config, pattern=("ip", "dh", "e"),
            argument="FIRST [LAST]", argument_max=2, multi_validator=validate_exclusion,
            description="Addresses DHCP must not hand out",
        ),
        CommandSpec(
            name="no ip dhcp excluded-address", mode=config, pattern=("no", "ip", "dh", "e"),
            argument="FIRST [LAST]", argument_max=2, multi_validator=validate_exclusion,
        ),
        CommandSpec(
            name="ip dhcp pool", mode=config, pattern=("ip", "dh", "p"), argument="NAME",
            description="Configure a DHCP address pool",
        ),
        CommandSpec(
            name="no ip dhcp pool", mode=config, pattern=("no", "ip", "dh", "p"),
            argument="NAME",
        ),
        CommandSpec(
            name="network", mode=pool, pattern=("n",), argument="A.B.C.D [MASK]",
            argument_max=2, multi_validator=validate_pool_network,
            description="Network the addresses come from",
        ),
        CommandSpec(
            name="default-router", mode=pool, pattern=("de",), argument="A.B.C.D",
            argument_validator=IPv4Address, description="Default gateway for the clients",
        ),
        CommandSpec(
            name="dns-server", mode=pool, pattern=("dn",), argument="A.B.C.D ...",
            argument_max=8, multi_validator=_addresses, description="DNS servers",
        ),
        CommandSpec(
            name="domain-name", mode=pool, pattern=("do",), argument="NAME",
            description="Domain name",
        ),
        CommandSpec(
            name="ip helper-address", mode=interface, pattern=("ip", "h"), argument="A.B.C.D",
            argument_validator=IPv4Address,
            description="Pass DHCP requests on to this server",
        ),
        CommandSpec(
            name="no ip helper-address", mode=interface, pattern=("no", "ip", "h"),
            argument="[A.B.C.D]", argument_min=0, argument_validator=IPv4Address,
        ),
        CommandSpec(
            name="clear ip dhcp binding", mode=ConfigMode.PRIVILEGED_EXEC,
            pattern=("cl", "ip", "dh", "b"), argument="*|A.B.C.D",
            argument_validator=validate_clear, description="Forget leases",
        ),
    ]
    for option, prefix in (
        ("network", "n"), ("default-router", "de"), ("dns-server", "dn"), ("domain-name", "do"),
    ):
        specs.append(
            CommandSpec(
                name=f"no {option}", mode=pool, pattern=("no", prefix), argument="[...]",
                argument_min=0, free_text=True,
            )
        )
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs.append(
            CommandSpec(
                name="show ip dhcp binding", mode=mode, pattern=("sh", "ip", "dh", "b"),
                description="Show the addresses handed out",
            )
        )
    return specs


def dhcp_host_specs() -> list[CommandSpec]:
    """CommandSpecs registered only on end hosts, in both EXEC modes."""
    specs: list[CommandSpec] = []
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs += [
            CommandSpec(
                name="ipconfig", mode=mode, pattern=("ipc",),
                description="Show address, gateway and DNS server",
            ),
        ]
    return specs


__all__ = [
    "DhcpClientMixin",
    "DhcpConfigMixin",
    "config_lines",
    "dhcp_host_specs",
    "dhcp_router_specs",
    "ipconfig",
    "show_dhcp_binding",
]
