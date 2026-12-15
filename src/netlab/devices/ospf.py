"""OSPF configuration of a router."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network

from pydantic import BaseModel, ConfigDict, Field


class OspfNetwork(BaseModel):
    """One ``network`` statement: interfaces with an address in it take part."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    network: IPv4Network
    area: int = Field(ge=0, le=0xFFFFFFFF)


class OspfProcess(BaseModel):
    """``router ospf <id>`` and what is configured under it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    process_id: int = Field(ge=1, le=65535)
    router_id: IPv4Address | None = None
    networks: tuple[OspfNetwork, ...] = ()
    passive: tuple[str, ...] = ()
    default_originate: bool = False
    default_always: bool = False

    def area_of(self, address: IPv4Address) -> int | None:
        """The area an interface with ``address`` is in: the closest statement decides."""
        matches = [n for n in self.networks if address in n.network]
        return max(matches, key=lambda n: n.network.prefixlen).area if matches else None


__all__ = ["OspfNetwork", "OspfProcess"]
