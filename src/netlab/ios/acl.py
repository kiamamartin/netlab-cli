"""Access-list lines: from what is typed to entries, and back to text."""

from __future__ import annotations

from ipaddress import IPv4Address

from netlab.devices.acl import (
    ANY,
    PORT_NAMES,
    AccessList,
    AclAddress,
    AclEntry,
    AclKind,
    numbered_kind,
)
from netlab.ios.parser import ArgumentError


class _Tokens:
    """Reads tokens in turn, so every error can point at the right one."""

    def __init__(self, tokens: list[str], start: int) -> None:
        self.tokens = tokens
        self.index = start

    def peek(self) -> str | None:
        return self.tokens[self.index].lower() if self.index < len(self.tokens) else None

    def take(self, what: str) -> str:
        token = self.peek()
        if token is None:
            raise self.error(f"missing {what}")
        self.index += 1
        return token

    def error(self, message: str) -> ArgumentError:
        return ArgumentError(message, index=self.index)

    def address(self) -> IPv4Address:
        token = self.take("address")
        try:
            return IPv4Address(token)
        except ValueError as exc:
            self.index -= 1
            raise self.error(str(exc)) from exc

    def port(self, protocol: str) -> int | None:
        if protocol not in PORT_NAMES or self.peek() != "eq":
            return None
        self.index += 1
        token = self.take("port")
        if token in PORT_NAMES[protocol]:
            return PORT_NAMES[protocol][token]
        if token.isascii() and token.isdecimal() and int(token) <= 65535:
            return int(token)
        self.index -= 1
        raise self.error(f"unknown port {token!r}")


def _address(tokens: _Tokens, kind: AclKind) -> AclAddress:
    """``any``, ``host A.B.C.D`` or ``A.B.C.D WILDCARD``.

    Only a standard list may leave out the wildcard, which then means one host.
    """
    if tokens.peek() == "any":
        tokens.index += 1
        return AclAddress()
    if tokens.peek() == "host":
        tokens.index += 1
        return AclAddress.of(str(tokens.address()))
    address = str(tokens.address())
    if kind == "standard" and tokens.peek() is None:
        return AclAddress.of(address)
    return AclAddress.of(address, int(tokens.address()))


def parse_entry(tokens: list[str], kind: AclKind, start: int = 0) -> AclEntry:
    """Parse ``permit|deny|remark ...`` from ``tokens[start:]``."""
    reader = _Tokens(tokens, start)
    action = reader.take("permit, deny or remark")
    if action not in ("permit", "deny", "remark"):
        reader.index -= 1
        raise reader.error("expected permit, deny or remark")
    if action == "remark":
        reader.take("text")
        return AclEntry(action="remark", text=" ".join(tokens[start + 1 :]))
    if kind == "standard":
        entry = AclEntry(action=action, source=_address(reader, kind))
    else:
        protocol = reader.take("protocol")
        if protocol not in ("ip", "icmp", "tcp", "udp", "ospf"):
            reader.index -= 1
            raise reader.error(f"unknown protocol {protocol!r}")
        source, source_port = _address(reader, kind), reader.port(protocol)
        destination, destination_port = _address(reader, kind), reader.port(protocol)
        icmp_type, established = None, False
        if protocol == "icmp" and reader.peek() in ("echo", "echo-reply"):
            icmp_type = reader.take("type")
        elif protocol == "tcp" and reader.peek() == "established":
            reader.index += 1
            established = True
        entry = AclEntry(
            action=action, protocol=protocol, source=source, source_port=source_port,
            destination=destination, destination_port=destination_port,
            icmp_type=icmp_type, established=established,
        )
    if reader.peek() is not None:
        raise reader.error("unexpected input")
    return entry


def parse_numbered(tokens: list[str]) -> tuple[str, AclEntry]:
    """Parse the arguments of ``access-list``: a number and an entry."""
    name = parse_number(tokens[0])
    kind = numbered_kind(name)
    assert kind is not None
    return name, parse_entry(tokens, kind, start=1)


def parse_number(token: str) -> str:
    if numbered_kind(token) is None:
        raise ValueError("expected 1-199 or 1300-2699")
    return str(int(token))


def parse_name(token: str) -> str:
    """The name or number of a list, as ``ip access-group`` takes it."""
    if token[0].isdecimal():
        return parse_number(token)
    return token


def parse_list(tokens: list[str]) -> tuple[AclKind, str]:
    """Parse ``standard|extended NAME``."""
    kind = next((k for k in ("standard", "extended") if k.startswith(tokens[0].lower())), None)
    if kind is None:
        raise ArgumentError("expected standard or extended", index=0)
    if len(tokens) == 1:
        raise ArgumentError("missing name", index=1)
    try:
        name = parse_name(tokens[1])
    except ValueError as exc:
        raise ArgumentError(str(exc), index=1) from exc
    if numbered_kind(name) not in (None, kind):
        raise ArgumentError(f"{name} is not a number for {kind} lists", index=1)
    return kind, name


def parse_group(tokens: list[str]) -> tuple[str, str]:
    """Parse ``NAME in|out``."""
    name = parse_name(tokens[0])
    if len(tokens) == 1:
        raise ArgumentError("missing direction", index=1)
    if tokens[1].lower() not in ("in", "out"):
        raise ArgumentError("expected in or out", index=1)
    return name, tokens[1].lower()


def parse_removal(tokens: list[str], kind: AclKind) -> int | AclEntry:
    """Parse what follows ``no`` in a list: a sequence number or an entry."""
    if tokens[0].isascii() and tokens[0].isdecimal():
        if len(tokens) > 1:
            raise ArgumentError("unexpected input", index=1)
        return int(tokens[0])
    return parse_entry(tokens, kind)


# --- Text -------------------------------------------------------------------------


def _address_text(address: AclAddress, *, standard: bool, listing: bool) -> str:
    if address.wildcard == ANY:
        return "any"
    if address.wildcard == 0:
        return str(address.address) if standard else f"host {address.address}"
    separator = ", wildcard bits " if standard and listing else " "
    return f"{address.address}{separator}{IPv4Address(address.wildcard)}"


def entry_text(entry: AclEntry, kind: AclKind, *, listing: bool = False) -> str:
    """The entry as configured; ``listing`` words it as ``show access-lists``."""
    if entry.action == "remark":
        return f"remark {entry.text}"
    source = _address_text(entry.source, standard=kind == "standard", listing=listing)
    if kind == "standard":
        return f"{entry.action} {source}"

    def port(number: int | None) -> str:
        if number is None:
            return ""
        names = {value: name for name, value in PORT_NAMES[entry.protocol].items()}
        return f" eq {names.get(number, number)}"

    destination = _address_text(entry.destination, standard=False, listing=listing)
    text = f"{entry.action} {entry.protocol} {source}{port(entry.source_port)} "
    text += f"{destination}{port(entry.destination_port)}"
    if entry.icmp_type:
        text += f" {entry.icmp_type}"
    return text + (" established" if entry.established else "")


def config_lines(access_list: AccessList) -> list[str]:
    """The list as ``show running-config`` prints it."""
    kind = access_list.kind
    if numbered_kind(access_list.name) is not None:
        return [
            f"access-list {access_list.name} {entry_text(entry, kind)}"
            for entry in access_list.entries
        ]
    return [
        f"ip access-list {kind} {access_list.name}",
        *(f" {entry.sequence} {entry_text(entry, kind)}" for entry in access_list.entries),
    ]


__all__ = [
    "config_lines",
    "entry_text",
    "parse_entry",
    "parse_group",
    "parse_list",
    "parse_name",
    "parse_number",
    "parse_numbered",
    "parse_removal",
]
