"""IPv6 settings as configured: addresses and static routes.

What they lead to (link-local addresses, addresses learned by SLAAC, the routing
table) depends on the network and is worked out in :mod:`netlab.network.ipv6`.
"""

from __future__ import annotations

from ipaddress import IPv6Address, IPv6Interface, IPv6Network

from pydantic import BaseModel, ConfigDict, Field

LINK_LOCAL = IPv6Network("fe80::/10")


class Ipv6Address(BaseModel):
    """One ``ipv6 address``: with ``eui64``, the host part came from the hardware address."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: IPv6Interface
    eui64: bool = False


class Ipv6Route(BaseModel):
    """One ``ipv6 route``: by way of a next hop, out of an interface, or both.

    A link-local next hop only means something on one link, so it needs the
    interface too.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    network: IPv6Network
    interface: str | None = None
    next_hop: IPv6Address | None = None
    distance: int = Field(default=1, ge=1, le=254)


def eui64(network: IPv6Network, mac: str) -> IPv6Address:
    """The address in a /64 whose host part is the modified EUI-64 of ``mac``.

    ``mac`` is written as IOS shows it, ``0256.7441.fc1f``: the universal/local
    bit is flipped and FFFE goes in the middle.
    """
    octets = bytes.fromhex(mac.replace(".", ""))
    host = bytes([octets[0] ^ 0x02, *octets[1:3], 0xFF, 0xFE, *octets[3:6]])
    return IPv6Address(int(network.network_address) | int.from_bytes(host, "big"))


def ios_text(address: IPv6Address | IPv6Interface | IPv6Network) -> str:
    """An address as IOS shows it: compressed, in capitals."""
    return str(address).upper()


__all__ = ["LINK_LOCAL", "Ipv6Address", "Ipv6Route", "eui64", "ios_text"]
