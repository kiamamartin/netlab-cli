"""Address translation configured on a router, and the traffic it has seen."""

from __future__ import annotations

from ipaddress import IPv4Address

from pydantic import BaseModel, ConfigDict, Field


class NatStatic(BaseModel):
    """One inside address with its own outside address, in both directions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    local: IPv4Address
    outside: IPv4Address


class NatPool(BaseModel):
    """Outside addresses to hand out, both ends included."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    first: IPv4Address
    last: IPv4Address
    prefix: int = Field(ge=1, le=32)

    def __contains__(self, address: IPv4Address) -> bool:
        return self.first <= address <= self.last


class NatRule(BaseModel):
    """Translate what ``access_list`` permits, to a pool or an interface address."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    access_list: str
    pool: str | None = None
    interface: str | None = None
    overload: bool = False


class NatFlow(BaseModel):
    """Traffic that was translated, for ``show ip nat translations``.

    Only who talked to whom: the outside address follows from the
    configuration.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    protocol: str
    local: IPv4Address
    local_port: int
    remote: IPv4Address
    remote_port: int | None = None


class NatConfig(BaseModel):
    """Everything under ``ip nat`` in global configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    static: tuple[NatStatic, ...] = ()
    pools: tuple[NatPool, ...] = ()
    rules: tuple[NatRule, ...] = ()

    def pool(self, name: str | None) -> NatPool | None:
        return next((pool for pool in self.pools if pool.name == name), None)


__all__ = ["NatConfig", "NatFlow", "NatPool", "NatRule", "NatStatic"]
