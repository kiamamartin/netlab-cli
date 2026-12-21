"""HSRP as configured on a router interface: ``standby`` groups."""

from __future__ import annotations

from ipaddress import IPv4Address

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_PRIORITY = 100


class StandbyGroup(BaseModel):
    """One ``standby <group>``: the virtual address, priority and preemption."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ip: IPv4Address | None = None
    priority: int = Field(default=DEFAULT_PRIORITY, ge=0, le=255)
    preempt: bool = False


def virtual_mac(group: int) -> str:
    """The HSRP version 1 virtual MAC address, as IOS shows it."""
    return f"0000.0c07.ac{group:02x}"


__all__ = ["DEFAULT_PRIORITY", "StandbyGroup", "virtual_mac"]
