"""DHCP server configuration and the addresses it has handed out."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network

from pydantic import BaseModel, ConfigDict


class DhcpPool(BaseModel):
    """One ``ip dhcp pool``. It serves nobody until it has a network."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    network: IPv4Network | None = None
    default_router: IPv4Address | None = None
    dns_servers: tuple[IPv4Address, ...] = ()
    domain_name: str | None = None


class DhcpExclusion(BaseModel):
    """Addresses the server never hands out, both ends included."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    first: IPv4Address
    last: IPv4Address


class DhcpBinding(BaseModel):
    """An address in use by a client, known by its lab name (``node_id``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: IPv4Address
    client: str
    pool: str


__all__ = ["DhcpBinding", "DhcpExclusion", "DhcpPool"]
