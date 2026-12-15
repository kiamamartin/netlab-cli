"""IPv4 access lists: what is configured, and which packets it lets through."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from netlab.core.errors import InvalidOperationError

ANY = 0xFFFFFFFF
AclKind = Literal["standard", "extended"]
Protocol = Literal["ip", "icmp", "tcp", "udp", "ospf"]

# IOS shows these ports by name; all others, such as 22 and 443, as numbers.
PORT_NAMES: dict[str, dict[str, int]] = {
    "tcp": {"ftp-data": 20, "ftp": 21, "telnet": 23, "smtp": 25, "domain": 53, "www": 80,
            "pop3": 110},
    "udp": {"domain": 53, "bootps": 67, "bootpc": 68, "tftp": 69, "ntp": 123, "snmp": 161,
            "syslog": 514},
}


@dataclass(frozen=True)
class Packet:
    """The header fields an access list can look at."""

    source: IPv4Address
    destination: IPv4Address
    protocol: str = "icmp"
    source_port: int | None = None
    destination_port: int | None = None
    is_reply: bool = False


class AclAddress(BaseModel):
    """An address and wildcard mask; wildcard bits that are 1 are ignored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: IPv4Address = IPv4Address(0)
    wildcard: int = Field(default=ANY, ge=0, le=ANY)

    @classmethod
    def of(cls, address: str, wildcard: int = 0) -> AclAddress:
        """Ignored bits are cleared, as IOS does when it stores an entry."""
        return cls(address=IPv4Address(int(IPv4Address(address)) & ~wildcard), wildcard=wildcard)

    def matches(self, address: IPv4Address) -> bool:
        return (int(address) ^ int(self.address)) & ~self.wildcard & ANY == 0


class AclEntry(BaseModel):
    """One line of an access list. A standard list only uses ``source``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int = Field(default=0, ge=0)  # 0: the list gives the next number
    action: Literal["permit", "deny", "remark"]
    text: str = ""  # of a remark
    protocol: Protocol = "ip"
    source: AclAddress = AclAddress()
    source_port: int | None = Field(default=None, ge=0, le=65535)
    destination: AclAddress = AclAddress()
    destination_port: int | None = Field(default=None, ge=0, le=65535)
    icmp_type: Literal["echo", "echo-reply"] | None = None
    established: bool = False

    def matches(self, packet: Packet) -> bool:
        return (
            self.action != "remark"
            and self.protocol in ("ip", packet.protocol)
            and self.source.matches(packet.source)
            and self.destination.matches(packet.destination)
            and self.source_port in (None, packet.source_port)
            and self.destination_port in (None, packet.destination_port)
            and (self.icmp_type is None or (self.icmp_type == "echo-reply") == packet.is_reply)
            and (not self.established or packet.is_reply)
        )


class AccessList(BaseModel):
    """Entries in the order they are checked; the first match decides."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    kind: AclKind
    entries: tuple[AclEntry, ...] = ()

    def adding(self, entry: AclEntry) -> AccessList:
        """With ``entry`` at its sequence number, or at the end without one."""
        unnumbered = [e.model_copy(update={"sequence": 0}) for e in self.entries]
        if entry.sequence == 0:
            if entry.action != "remark" and entry in unnumbered:
                return self  # IOS keeps the first of two equal lines
            last = max((e.sequence for e in self.entries), default=0)
            entry = entry.model_copy(update={"sequence": last + 10})
        elif any(e.sequence == entry.sequence for e in self.entries):
            raise InvalidOperationError("Duplicate sequence number")
        ordered = sorted([*self.entries, entry], key=lambda e: e.sequence)
        return self.model_copy(update={"entries": tuple(ordered)})

    def removing(self, which: int | AclEntry) -> AccessList:
        """Without the entry that has this sequence number, or says this."""
        kept = tuple(
            e for e in self.entries
            if which not in (e.sequence, e.model_copy(update={"sequence": 0}))
        )
        if len(kept) == len(self.entries):
            raise InvalidOperationError("No matching entry to delete")
        return self.model_copy(update={"entries": kept})

    def deciding_entry(self, packet: Packet) -> AclEntry | None:
        """The first entry that matches; none means the implicit deny."""
        return next((entry for entry in self.entries if entry.matches(packet)), None)

    @property
    def filters(self) -> bool:
        """An applied list without a permit or deny line lets everything through."""
        return any(entry.action != "remark" for entry in self.entries)


def numbered_kind(name: str) -> AclKind | None:
    """The kind a numbered list has, or ``None`` if the number is not one."""
    if not (name.isascii() and name.isdecimal()):
        return None
    number = int(name)
    if 1 <= number <= 99 or 1300 <= number <= 1999:
        return "standard"
    if 100 <= number <= 199 or 2000 <= number <= 2699:
        return "extended"
    return None


__all__ = [
    "ANY",
    "PORT_NAMES",
    "AccessList",
    "AclAddress",
    "AclEntry",
    "AclKind",
    "Packet",
    "numbered_kind",
]
