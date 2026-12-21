"""Router model (doc §13)."""

from ipaddress import IPv4Address, IPv4Network

from pydantic import BaseModel, ConfigDict, Field

from netlab.core.enums import DeviceType
from netlab.devices.acl import AccessList
from netlab.devices.base import Device
from netlab.devices.dhcp import DhcpBinding, DhcpExclusion, DhcpPool
from netlab.devices.discovery import Discovery
from netlab.devices.ipv6 import Ipv6Route
from netlab.devices.management import Management
from netlab.devices.monitoring import Monitoring
from netlab.devices.nat import NatConfig, NatFlow
from netlab.devices.ospf import OspfProcess


class StaticRoute(BaseModel):
    """One configured ``ip route``, whether or not it is usable right now."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    network: IPv4Network
    next_hop: IPv4Address
    distance: int = Field(default=1, ge=1, le=255)


class Router(Device):
    """A Layer-3 router.

    Only configured routes are stored; the routing table is worked out from
    them in :mod:`netlab.network.routing`. Subinterfaces are modelled as
    ``Interface`` entries with a ``parent`` and an ``encapsulation_vlan``.
    """

    device_type: DeviceType = DeviceType.ROUTER
    static_routes: list[StaticRoute] = Field(default_factory=list)
    ospf: OspfProcess | None = None
    nat: NatConfig = NatConfig()
    nat_flows: list[NatFlow] = Field(default_factory=list)
    access_lists: dict[str, AccessList] = Field(default_factory=dict)
    dhcp_pools: dict[str, DhcpPool] = Field(default_factory=dict)
    dhcp_excluded: list[DhcpExclusion] = Field(default_factory=list)
    dhcp_bindings: list[DhcpBinding] = Field(default_factory=list)
    management: Management = Management()
    discovery: Discovery = Discovery()  # CDP and LLDP
    monitoring: Monitoring = Monitoring()  # NTP, syslog and SNMP
    ipv6_routing: bool = False  # ipv6 unicast-routing
    ipv6_routes: list[Ipv6Route] = Field(default_factory=list)

    def add_static_route(self, route: StaticRoute) -> None:
        """Configure ``route``; the same next hop again only changes its distance."""
        kept = [
            r for r in self.static_routes
            if (r.network, r.next_hop) != (route.network, route.next_hop)
        ]
        self.static_routes = [*kept, route]

    def remove_static_routes(
        self,
        network: IPv4Network,
        next_hop: IPv4Address | None = None,
        distance: int | None = None,
    ) -> bool:
        """Remove every route that matches; returns whether there was one."""
        kept = [
            r for r in self.static_routes
            if r.network != network
            or next_hop not in (None, r.next_hop)
            or distance not in (None, r.distance)
        ]
        removed = len(kept) < len(self.static_routes)
        self.static_routes = kept
        return removed
