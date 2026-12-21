"""NTP, syslog and SNMP commands on routers and switches, their configuration and ``show``.

Also ``ip default-gateway`` in a switch's global configuration: the way its own
traffic, such as NTP and syslog, leaves for other networks.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from typing import TYPE_CHECKING

from netlab.core.enums import DeviceType
from netlab.core.errors import InvalidOperationError
from netlab.devices.monitoring import SEVERITIES, SnmpCommunity, SnmpTrapHost
from netlab.devices.switch import Switch
from netlab.ios.parser import ArgumentError, CommandSpec
from netlab.network.monitoring import (
    NTP_PORT,
    OWN_CLOCK,
    SERVER_STRATUM,
    Sync,
    ntp_sync,
    syslog_problem,
)
from netlab.network.reachability import send_udp

if TYPE_CHECKING:  # pragma: no cover - typing only
    from netlab.devices.monitoring import Monitoring
    from netlab.devices.router import Router
    from netlab.ios.machine import CliSession
    from netlab.network.state import NetworkState


# --- Arguments --------------------------------------------------------------------


def _is(token: str, word: str) -> bool:
    return bool(token) and word.startswith(token.lower())


def _address(token: str, index: int = 0) -> IPv4Address:
    try:
        return IPv4Address(token)
    except ValueError as exc:
        raise ArgumentError("expected an IPv4 address", index=index) from exc


def validate_address(value: str) -> IPv4Address:
    return _address(value)


def validate_level(value: str) -> int:
    """A syslog level by name (``warnings``, ``warn``) or number, 0 to 7."""
    if value.isdecimal() and int(value) < len(SEVERITIES):
        return int(value)
    matches = [index for index, name in enumerate(SEVERITIES) if _is(value, name)]
    if len(matches) != 1:
        raise ArgumentError("expected a level, 0 to 7, or its name, such as warnings", index=0)
    return matches[0]


def validate_buffered(tokens: list[str]) -> int:
    """``[size] [level]``: the size is accepted and left out; the level defaults to debugging."""
    if tokens and tokens[0].isdecimal() and int(tokens[0]) >= len(SEVERITIES):
        if not 4096 <= int(tokens[0]) <= 2147483647:
            raise ArgumentError("expected a size, 4096 bytes or more", index=0)
        tokens = tokens[1:]
    if len(tokens) > 1:
        raise ArgumentError("expected one level", index=1)
    return validate_level(tokens[0]) if tokens else 7


def validate_master(tokens: list[str]) -> int:
    if len(tokens) == 1 and tokens[0].isdecimal() and 1 <= int(tokens[0]) <= 15:
        return int(tokens[0])
    raise ArgumentError("expected a stratum, 1 to 15", index=0)


def validate_timezone(tokens: list[str]) -> tuple[str, int, int]:
    """``NAME HOURS [MINUTES]``, such as ``EST -5`` or ``IST 5 30``."""
    if len(tokens) < 2:
        raise ArgumentError("expected a name and the hours from UTC", index=len(tokens))
    name, hours = tokens[0], tokens[1]
    if not (hours.lstrip("-").isdecimal() and -23 <= int(hours) <= 23):
        raise ArgumentError("expected hours from UTC, -23 to 23", index=1)
    minutes = tokens[2] if len(tokens) > 2 else "0"
    if not (minutes.isdecimal() and int(minutes) <= 59):
        raise ArgumentError("expected minutes, 0 to 59", index=2)
    return name, int(hours), int(minutes)


def validate_community(tokens: list[str]) -> tuple[str, SnmpCommunity]:
    """``NAME [ro|rw] [ACCESS-LIST]``."""
    name, rest = tokens[0], tokens[1:]
    access = "ro"
    if rest and rest[0].lower() in ("ro", "rw"):
        access, rest = rest[0].lower(), rest[1:]
    if len(rest) > 1:
        raise ArgumentError("expected one access list", index=len(tokens) - len(rest) + 1)
    return name, SnmpCommunity(access=access, access_list=rest[0] if rest else None)


def validate_trap_host(tokens: list[str]) -> SnmpTrapHost:
    """``A.B.C.D [version 1|2c] COMMUNITY``."""
    address, rest, version = _address(tokens[0]), tokens[1:], "1"
    if rest and _is(rest[0], "version"):
        if len(rest) < 2 or rest[1].lower() not in ("1", "2c"):
            raise ArgumentError("expected 1 or 2c", index=2)
        version, rest = rest[1].lower(), rest[2:]
    if len(rest) != 1:
        raise ArgumentError("expected the community", index=len(tokens) - len(rest))
    return SnmpTrapHost(address=address, community=rest[0], version=version)


def validate_show_ntp(value: str) -> str:
    for word in ("status", "associations"):
        if _is(value, word):
            return word
    raise ArgumentError("expected status or associations", index=0)


def validate_show_snmp(tokens: list[str]) -> str:
    if not tokens:
        return "summary"
    for word in ("community", "host"):
        if len(tokens) == 1 and _is(tokens[0], word):
            return word
    raise ArgumentError("expected community or host", index=0)


# --- Handlers -----------------------------------------------------------------------


class MonitoringMixin:
    """NTP, logging and SNMP on routers and switches; a switch's default gateway."""

    session: CliSession

    def _change(self, **update: object) -> str:
        device = self.session.require_managed()
        device.monitoring = device.monitoring.model_copy(update=update)
        return ""

    def _settings(self) -> Monitoring:
        return self.session.require_managed().monitoring

    def cmd_ntp_server(self, address: object) -> str:
        servers = self._settings().ntp_servers
        return self._change(ntp_servers=servers + (address,) if address not in servers else servers)

    def cmd_no_ntp_server(self, address: object) -> str:
        servers = self._settings().ntp_servers
        if address not in servers:
            raise InvalidOperationError(f"{address} is not an NTP server here")
        return self._change(ntp_servers=tuple(s for s in servers if s != address))

    def cmd_ntp_master(self, stratum: object) -> str:
        return self._change(ntp_master=8 if stratum is None else stratum)  # IOS's default

    def cmd_no_ntp_master(self, _argument: object) -> str:
        return self._change(ntp_master=None)

    def cmd_clock_timezone(self, zone: object) -> str:
        return self._change(timezone=zone)

    def cmd_no_clock_timezone(self, _argument: object) -> str:
        return self._change(timezone=None)

    def cmd_logging_host(self, address: object) -> str:
        hosts = self._settings().logging_hosts
        return self._change(logging_hosts=hosts + (address,) if address not in hosts else hosts)

    def cmd_no_logging_host(self, address: object) -> str:
        hosts = self._settings().logging_hosts
        if address not in hosts:
            raise InvalidOperationError(f"logs are not sent to {address}")
        return self._change(logging_hosts=tuple(h for h in hosts if h != address))

    def cmd_logging_trap(self, level: object) -> str:
        return self._change(logging_trap=level)

    def cmd_no_logging_trap(self, _argument: object) -> str:
        return self._change(logging_trap=6)

    def cmd_logging_buffered(self, level: object) -> str:
        return self._change(logging_buffered=7 if level is None else level)  # debugging

    def cmd_no_logging_buffered(self, _argument: object) -> str:
        return self._change(logging_buffered=None)

    def cmd_snmp_community(self, argument: object) -> str:
        name, community = argument  # type: ignore[misc]
        return self._change(
            snmp_communities={**self._settings().snmp_communities, name: community}
        )

    def cmd_no_snmp_community(self, argument: object) -> str:
        name = argument[0]  # type: ignore[index]
        communities = dict(self._settings().snmp_communities)
        if communities.pop(name, None) is None:
            raise InvalidOperationError(f"There is no community {name}")
        return self._change(snmp_communities=communities)

    def cmd_snmp_location(self, text: object) -> str:
        return self._change(snmp_location=str(text))

    def cmd_no_snmp_location(self, _text: object) -> str:
        return self._change(snmp_location=None)

    def cmd_snmp_contact(self, text: object) -> str:
        return self._change(snmp_contact=str(text))

    def cmd_no_snmp_contact(self, _text: object) -> str:
        return self._change(snmp_contact=None)

    def cmd_snmp_host(self, host: object) -> str:
        kept = tuple(
            h for h in self._settings().snmp_hosts
            if h.address != host.address  # type: ignore[attr-defined]
        )
        return self._change(snmp_hosts=(*kept, host))

    def cmd_no_snmp_host(self, address: object) -> str:
        hosts = self._settings().snmp_hosts
        if all(host.address != address for host in hosts):
            raise InvalidOperationError(f"{address} is not a notification host")
        return self._change(snmp_hosts=tuple(h for h in hosts if h.address != address))

    def cmd_snmp_traps(self, _argument: object) -> str:
        return self._change(snmp_traps=True)

    def cmd_no_snmp_traps(self, _argument: object) -> str:
        return self._change(snmp_traps=False)

    def cmd_switch_gateway(self, address: object) -> str:
        switch = self.session.require_switch()
        switch.default_gateway = address  # type: ignore[assignment]
        return ""

    def cmd_no_switch_gateway(self, _argument: object) -> str:
        self.session.require_switch().default_gateway = None
        return ""

    def cmd_show_ntp(self, what: object) -> str:
        device = self.session.require_managed()
        if what == "status":
            return show_ntp_status(self.session.state, device)
        return show_ntp_associations(self.session.state, device)

    def cmd_show_clock(self, _argument: object) -> str:
        device = self.session.require_managed()
        return show_clock(self.session.state, device, datetime.now(UTC))

    def cmd_show_logging(self, _argument: object) -> str:
        return show_logging(self.session.state, self.session.require_managed())

    def cmd_show_snmp(self, what: object) -> str:
        settings = self._settings()
        if what == "community":
            return show_snmp_community(settings)
        if what == "host":
            return show_snmp_host(settings)
        return show_snmp(settings)


# --- Output -------------------------------------------------------------------------


def show_ntp_status(state: NetworkState, device: Router | Switch) -> str:
    sync = ntp_sync(state, device)
    if isinstance(sync, str):
        first = "Clock is unsynchronized, stratum 16, no reference clock"
    else:
        reference = ".LOCL." if sync.reference == OWN_CLOCK else sync.reference
        first = f"Clock is synchronized, stratum {sync.stratum}, reference is {reference}"
    return "\n".join([
        first,
        "nominal freq is 250.0000 Hz, actual freq is 250.0000 Hz, precision is 2**10",
    ])


def show_ntp_associations(state: NetworkState, device: Router | Switch) -> str:
    sync = ntp_sync(state, device)
    chosen = sync.reference if isinstance(sync, Sync) else None
    lines = ["  address         ref clock       st   when   poll reach  delay  offset   disp"]
    if device.monitoring.ntp_master is not None:
        mark = "*" if chosen == OWN_CLOCK else " "
        lines.append(_association(mark, OWN_CLOCK, ".LOCL.", device.monitoring.ntp_master - 1))
    for address in device.monitoring.ntp_servers:
        reference, stratum = _peer(state, device, address)
        mark = "*" if chosen == str(address) else ("+" if stratum < 16 else " ")
        lines.append(_association(mark, str(address), reference, stratum))
    lines.append(" * sys.peer, # selected, + candidate, - outlyer, x falseticker, ~ configured")
    return "\n".join(lines)


def _association(mark: str, address: str, reference: str, stratum: int) -> str:
    live = stratum < 16
    when, reach = ("12", "377") if live else ("-", "0")
    delay, disp = ("1.000", "0.500") if live else ("0.000", "15937.")
    return (
        f"{mark}~{address:<15} {reference:<15} {stratum:>2} {when:>6}     64 {reach:>5}"
        f"  {delay}   0.000  {disp}"
    )


def _peer(state: NetworkState, device: Router | Switch, address: IPv4Address) -> tuple[str, int]:
    """The reference clock and stratum an NTP server answers with; 16 when it does not."""
    from netlab.devices.router import Router

    answer = send_udp(state, device.node_id, address, NTP_PORT)
    if isinstance(answer, str):
        return ".INIT.", 16
    server = answer[0]
    if server.device_type is DeviceType.SERVER:
        return ".GPS.", SERVER_STRATUM
    if isinstance(server, Router | Switch) and server is not device:
        theirs = ntp_sync(state, server, frozenset({device.node_id}))
        if isinstance(theirs, Sync):
            reference = ".LOCL." if theirs.reference == OWN_CLOCK else theirs.reference
            return reference, theirs.stratum
    return ".INIT.", 16


def show_clock(state: NetworkState, device: Router | Switch, now: datetime) -> str:
    """Unsynchronized time starts with ``*``, as on IOS."""
    zone = device.monitoring.timezone or ("UTC", 0, 0)
    sign = -1 if zone[1] < 0 else 1
    local = now + timedelta(hours=zone[1], minutes=sign * zone[2])
    mark = "" if isinstance(ntp_sync(state, device), Sync) else "*"
    return f"{mark}{local:%H:%M:%S}.{local.microsecond // 1000:03d} {zone[0]} {local:%a %b %d %Y}"


def show_logging(state: NetworkState, device: Router | Switch) -> str:
    settings = device.monitoring
    buffered = (
        "disabled" if settings.logging_buffered is None
        else f"level {SEVERITIES[settings.logging_buffered]}"
    )
    lines = [
        "Syslog logging: enabled (0 messages dropped, 0 flushes, 0 overruns)",
        "",
        "    Console logging: level debugging",
        "    Monitor logging: level debugging",
        f"    Buffer logging:  {buffered}",
        f"    Trap logging: level {SEVERITIES[settings.logging_trap]}",
    ]
    for address in settings.logging_hosts:
        link = "down" if syslog_problem(state, device, address) else "up"
        lines.append(f"        Logging to {address}  (udp port 514, link {link})")
    return "\n".join(lines)


def show_snmp(settings: Monitoring) -> str:
    if not settings.snmp_enabled:
        return "%SNMP agent not enabled"
    return "\n".join([
        "Chassis: FTX1234A1BC",
        f"Contact: {settings.snmp_contact or ''}",
        f"Location: {settings.snmp_location or ''}",
        "0 SNMP packets input",
        f"SNMP logging: {'enabled' if settings.snmp_hosts else 'disabled'}",
    ])


def show_snmp_community(settings: Monitoring) -> str:
    blocks = []
    for name, community in sorted(settings.snmp_communities.items()):
        access = "read-only" if community.access == "ro" else "read-write"
        acl = f"        access-list: {community.access_list}" if community.access_list else ""
        blocks.append("\n".join(filter(None, [
            f"Community name: {name}",
            f"storage-type: nonvolatile        active    {access}",
            acl,
        ])))
    return "\n\n".join(blocks) if blocks else "%SNMP agent not enabled"


def show_snmp_host(settings: Monitoring) -> str:
    blocks = [
        f"Notification host: {host.address}\tudp-port: 162\ttype: trap\n"
        f"user: {host.community}\tsecurity model: v{host.version}"
        for host in settings.snmp_hosts
    ]
    return "\n\n".join(blocks)


def global_config_lines(device: Router | Switch) -> list[str]:
    settings = device.monitoring
    lines = []
    if settings.timezone is not None:
        name, hours, minutes = settings.timezone
        lines.append(f"clock timezone {name} {hours} {minutes}")
    if settings.logging_buffered is not None:
        lines.append(f"logging buffered {SEVERITIES[settings.logging_buffered]}")
    if settings.logging_trap != 6:
        lines.append(f"logging trap {SEVERITIES[settings.logging_trap]}")
    lines += [f"logging host {address}" for address in settings.logging_hosts]
    if isinstance(device, Switch) and device.default_gateway is not None:
        lines.append(f"ip default-gateway {device.default_gateway}")
    for name, community in sorted(settings.snmp_communities.items()):
        acl = f" {community.access_list}" if community.access_list else ""
        lines.append(f"snmp-server community {name} {community.access.upper()}{acl}")
    if settings.snmp_location:
        lines.append(f"snmp-server location {settings.snmp_location}")
    if settings.snmp_contact:
        lines.append(f"snmp-server contact {settings.snmp_contact}")
    if settings.snmp_traps:
        lines.append("snmp-server enable traps")
    lines += [
        f"snmp-server host {host.address} version {host.version} {host.community}"
        for host in settings.snmp_hosts
    ]
    if settings.ntp_master is not None:
        lines.append(f"ntp master {settings.ntp_master}")
    lines += [f"ntp server {address}" for address in settings.ntp_servers]
    return lines


# --- Registration -------------------------------------------------------------------


def monitoring_specs(switch: bool) -> list[CommandSpec]:
    """NTP, logging and SNMP; with ``switch``, its ``ip default-gateway`` too."""
    from netlab.core.enums import ConfigMode

    config = ConfigMode.GLOBAL_CONFIG

    def both(name: str, pattern: tuple[str, ...], **options: object) -> list[CommandSpec]:
        no_options = {k: v for k, v in options.items() if k != "description"}
        return [
            CommandSpec(name=name, mode=config, pattern=pattern, **options),  # type: ignore[arg-type]
            CommandSpec(name=f"no {name}", mode=config, pattern=("no", *pattern),
                        **no_options),  # type: ignore[arg-type]
        ]

    address = {"argument": "A.B.C.D", "argument_validator": validate_address}
    optional = {"argument": "[...]", "argument_min": 0, "argument_max": 24,
                "multi_validator": lambda tokens: tokens}
    specs = [
        *both("ntp server", ("ntp", "se"), **address, description="Take the time from here"),
        CommandSpec(name="ntp master", mode=config, pattern=("ntp", "mas"),
                    argument="[STRATUM]", argument_min=0, argument_max=1,
                    multi_validator=validate_master,
                    description="Serve the time from this device's own clock"),
        CommandSpec(name="no ntp master", mode=config, pattern=("no", "ntp", "mas"),
                    **optional),
        CommandSpec(name="clock timezone", mode=config, pattern=("clock", "t"),
                    argument="NAME HOURS [MINUTES]", argument_min=2, argument_max=3,
                    multi_validator=validate_timezone, description="The local time zone"),
        CommandSpec(name="no clock timezone", mode=config, pattern=("no", "clock", "t"),
                    **optional),
        *both("logging host", ("logg", "h"), **address,
              description="Send log messages to this syslog server"),
        CommandSpec(name="logging trap", mode=config, pattern=("logg", "t"),
                    argument="LEVEL", argument_validator=validate_level,
                    description="The least severe messages sent to syslog servers"),
        CommandSpec(name="no logging trap", mode=config, pattern=("no", "logg", "t"),
                    **optional),
        CommandSpec(name="logging buffered", mode=config, pattern=("logg", "b"),
                    argument="[SIZE] [LEVEL]", argument_min=0, argument_max=2,
                    multi_validator=validate_buffered,
                    description="Keep log messages in memory, for show logging"),
        CommandSpec(name="no logging buffered", mode=config, pattern=("no", "logg", "b"),
                    **optional),
        CommandSpec(name="snmp-server community", mode=config, pattern=("snmp", "comm"),
                    argument="NAME [ro|rw] [ACL]", argument_max=3,
                    multi_validator=validate_community,
                    description="Let SNMP managers read, or write, with this string"),
        CommandSpec(name="no snmp-server community", mode=config,
                    pattern=("no", "snmp", "comm"), argument="NAME", argument_max=3,
                    multi_validator=lambda tokens: tokens),
        CommandSpec(name="snmp-server location", mode=config, pattern=("snmp", "loc"),
                    argument="TEXT", free_text=True, description="Where the device is"),
        CommandSpec(name="no snmp-server location", mode=config,
                    pattern=("no", "snmp", "loc"), **optional),
        CommandSpec(name="snmp-server contact", mode=config, pattern=("snmp", "cont"),
                    argument="TEXT", free_text=True, description="Who looks after it"),
        CommandSpec(name="no snmp-server contact", mode=config,
                    pattern=("no", "snmp", "cont"), **optional),
        CommandSpec(name="snmp-server host", mode=config, pattern=("snmp", "h"),
                    argument="A.B.C.D [version 1|2c] COMMUNITY", argument_max=4,
                    multi_validator=validate_trap_host,
                    description="Send SNMP notifications to this manager"),
        CommandSpec(name="no snmp-server host", mode=config, pattern=("no", "snmp", "h"),
                    argument="A.B.C.D", argument_max=4,
                    multi_validator=lambda tokens: _address(tokens[0])),
        CommandSpec(name="snmp-server enable traps", mode=config,
                    pattern=("snmp", "en", "t"), description="Send SNMP notifications"),
        CommandSpec(name="no snmp-server enable traps", mode=config,
                    pattern=("no", "snmp", "en", "t")),
    ]
    if switch:
        specs += [
            CommandSpec(name="ip default-gateway", mode=config, pattern=("ip", "default-gateway"),
                        **address,  # type: ignore[arg-type]
                        description="Where the switch sends its own traffic for other networks"),
            CommandSpec(name="no ip default-gateway", mode=config,
                        pattern=("no", "ip", "default-gateway"), **optional),  # type: ignore[arg-type]
        ]
    for mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC):
        specs += [
            CommandSpec(name="show ntp", mode=mode, pattern=("sh", "ntp"),
                        argument="status|associations", argument_validator=validate_show_ntp,
                        description="Whether the clock is synchronized, and to what"),
            CommandSpec(name="show clock", mode=mode, pattern=("sh", "clo"),
                        description="The time, with * when not synchronized"),
            CommandSpec(name="show logging", mode=mode, pattern=("sh", "logg"),
                        description="Logging levels and syslog servers"),
            CommandSpec(name="show snmp", mode=mode, pattern=("sh", "snmp"),
                        argument="[community|host]", argument_min=0, argument_max=1,
                        multi_validator=validate_show_snmp,
                        description="The SNMP agent, its communities or notification hosts"),
        ]
    return specs


__all__ = [
    "MonitoringMixin",
    "global_config_lines",
    "monitoring_specs",
    "show_clock",
]
