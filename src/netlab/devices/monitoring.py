"""NTP, syslog and SNMP settings of a router or switch."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SEVERITIES = (
    "emergencies", "alerts", "critical", "errors",
    "warnings", "notifications", "informational", "debugging",
)  # syslog levels 0 to 7: a level takes in every one below it


class SnmpCommunity(BaseModel):
    """A community string: read-only or read-write, and the access list it allows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    access: Literal["ro", "rw"] = "ro"
    access_list: str | None = None


class SnmpTrapHost(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    address: IPv4Address
    community: str
    version: Literal["1", "2c"] = "1"


class Monitoring(BaseModel):
    """Time, logs and SNMP. Off until configured, as on IOS."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ntp_servers: tuple[IPv4Address, ...] = ()
    ntp_master: int | None = Field(default=None, ge=1, le=15)  # stratum of its own clock
    timezone: tuple[str, int, int] | None = None  # name, hours, minutes from UTC
    logging_hosts: tuple[IPv4Address, ...] = ()
    logging_trap: int = Field(default=6, ge=0, le=7)  # informational
    logging_buffered: int | None = Field(default=None, ge=0, le=7)  # level; None: off
    snmp_communities: dict[str, SnmpCommunity] = Field(default_factory=dict)
    snmp_location: str | None = None
    snmp_contact: str | None = None
    snmp_hosts: tuple[SnmpTrapHost, ...] = ()
    snmp_traps: bool = False

    @property
    def snmp_enabled(self) -> bool:
        """The agent runs once anything SNMP is configured."""
        return bool(self.snmp_communities or self.snmp_hosts or self.snmp_location
                    or self.snmp_contact or self.snmp_traps)


__all__ = ["SEVERITIES", "Monitoring", "SnmpCommunity", "SnmpTrapHost"]
