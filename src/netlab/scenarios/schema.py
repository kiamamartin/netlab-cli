"""Declarative scenario schema (doc §18, §40).

Scenarios are pure data: a topology, optional initial state (for
troubleshooting labs), human-readable objectives, and deterministic grading
requirements. The loader (``netlab.scenarios.loader``) validates this schema
fail-early and builds the initial :class:`NetworkState`. The grading engine
(later stage) consumes the ``requirements`` list; no requirement logic lives
here.
"""

from __future__ import annotations

from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Interface, IPv6Network
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from netlab.core.enums import DeviceType
from netlab.devices.interface import (
    MAX_VLAN,
    MIN_VLAN,
    canonical_interface_name,
)

SCENARIO_ID_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"


class Difficulty(StrEnum):
    """Scenario difficulty levels 1-5 (doc §20)."""

    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"
    EXAM = "exam"
    TROUBLESHOOTING = "troubleshooting"


class SkillTag(StrEnum):
    """Recognized skill tags used later for adaptive learning (doc §33)."""

    VLAN = "vlan"
    ACCESS_PORTS = "access-ports"
    TRUNKING = "trunking"
    NATIVE_VLAN = "native-vlan"
    ROUTER_ON_A_STICK = "router-on-a-stick"
    IPV4_ADDRESSING = "ipv4-addressing"
    SUBNETTING = "subnetting"
    STATIC_ROUTING = "static-routing"
    ACCESS_LISTS = "access-lists"
    DHCP = "dhcp"
    OSPF = "ospf"
    SPANNING_TREE = "spanning-tree"
    ETHERCHANNEL = "etherchannel"
    PORT_SECURITY = "port-security"
    NAT = "nat"
    DEFAULT_GATEWAY = "default-gateway"
    MANAGEMENT = "management"
    SSH = "ssh"
    IPV6 = "ipv6"
    HSRP = "hsrp"
    DHCP_SNOOPING = "dhcp-snooping"
    ARP_INSPECTION = "arp-inspection"
    DISCOVERY = "cdp-lldp"
    MONITORING = "ntp-syslog-snmp"
    TROUBLESHOOTING = "troubleshooting"


class MetadataSpec(BaseModel):
    """Scenario metadata (difficulty lives at the scenario top level)."""

    model_config = ConfigDict(extra="forbid")

    estimated_minutes: int | None = Field(default=None, gt=0)
    skills: list[SkillTag] = Field(default_factory=list)


class InterfaceSpec(BaseModel):
    """Declaration of a device interface in the topology.

    Only structural properties are declared here (name, subinterface parent,
    802.1Q encapsulation). Everything the student configures — switchport
    state, IP addressing, shutdown — starts at defaults or comes from
    ``initial_state``.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    parent: str | None = None
    encapsulation_vlan: int | None = Field(default=None, ge=MIN_VLAN, le=MAX_VLAN)

    @field_validator("name", "parent", mode="after")
    @classmethod
    def _canonical(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class DeviceSpec(BaseModel):
    """Declaration of a device in the topology."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: DeviceType
    interfaces: list[InterfaceSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _subinterface_parents_exist(self) -> Self:
        names = {spec.name for spec in self.interfaces}
        for spec in self.interfaces:
            if spec.parent is not None and spec.parent not in names:
                raise ValueError(
                    f"{self.name}: subinterface {spec.name} references missing "
                    f"parent {spec.parent}"
                )
        return self


class EndpointSpec(BaseModel):
    """``HOSTNAME:Interface`` reference to one end of a link.

    Accepts a plain string (``R1:Gi0/0/0``, as in the architecture document)
    or a mapping (``ref: R1:Gi0/0/0``).
    """

    model_config = ConfigDict(extra="forbid")

    ref: str

    @model_validator(mode="before")
    @classmethod
    def _wrap_plain_string(cls, data: object) -> object:
        if isinstance(data, str):
            return {"ref": data}
        return data

    @field_validator("ref", mode="after")
    @classmethod
    def _validate_ref(cls, value: str) -> str:
        if ":" not in value:
            raise ValueError(
                f"endpoint {value!r} must be HOSTNAME:Interface (e.g. R1:Gi0/0)"
            )
        hostname, _, interface = value.rpartition(":")
        if not hostname or not interface:
            raise ValueError(f"endpoint {value!r} must be HOSTNAME:Interface")
        try:
            canonical_interface_name(interface)
        except Exception as exc:
            raise ValueError(str(exc)) from exc
        return value


class LinkSpec(BaseModel):
    """Declaration of a link between two endpoints."""

    model_config = ConfigDict(extra="forbid")

    source: EndpointSpec
    destination: EndpointSpec


class TopologySpec(BaseModel):
    """Devices and links, validated for referential integrity."""

    model_config = ConfigDict(extra="forbid")

    devices: list[DeviceSpec] = Field(min_length=1)
    links: list[LinkSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_hostnames(self) -> Self:
        hostnames = [spec.name for spec in self.devices]
        if len(hostnames) != len(set(hostnames)):
            raise ValueError("device hostnames must be unique")
        return self


# --- Initial state (pre-configuration, e.g. broken networks) -------------------


class InitialVlanSpec(BaseModel):
    """A VLAN that exists before the lab starts."""

    model_config = ConfigDict(extra="forbid")

    device: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)
    name: str | None = None


class InitialSwitchportSpec(BaseModel):
    """Switchport settings applied to an interface at load time."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["access", "trunk"] | None = None
    access_vlan: int | None = Field(default=None, ge=MIN_VLAN, le=MAX_VLAN)
    native_vlan: int | None = Field(default=None, ge=MIN_VLAN, le=MAX_VLAN)
    allowed: str | None = None  # IOS VLAN list, e.g. "10,20-24" ("" = none)

    @field_validator("allowed")
    @classmethod
    def _valid_vlan_list(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from netlab.devices.interface import parse_vlan_list

        try:
            parse_vlan_list(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc
        return value


class InitialIpSpec(BaseModel):
    """IPv4 settings applied to an interface at load time."""

    model_config = ConfigDict(extra="forbid")

    address: IPv4Address
    prefix: int = Field(ge=0, le=32)


class InitialInterfaceSpec(BaseModel):
    """Configuration applied to one interface before the lab starts."""

    model_config = ConfigDict(extra="forbid")

    device: str
    interface: str
    description: str | None = None
    shutdown: bool | None = None
    switchport: InitialSwitchportSpec | None = None
    encapsulation: int | None = Field(default=None, ge=MIN_VLAN, le=MAX_VLAN)  # 802.1Q tag
    ip: InitialIpSpec | None = None

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class InitialHostSpec(BaseModel):
    """Host-level settings (default gateway) applied at load time."""

    model_config = ConfigDict(extra="forbid")

    device: str
    gateway: IPv4Address


class InitialRouteSpec(BaseModel):
    """A static route configured on a router at load time."""

    model_config = ConfigDict(extra="forbid")

    device: str
    network: IPv4Network
    next_hop: IPv4Address
    distance: int = Field(default=1, ge=1, le=255)


class InitialConfigurationSpec(BaseModel):
    """IOS configuration lines a device starts with; on a host, its EXEC commands."""

    model_config = ConfigDict(extra="forbid")

    device: str
    commands: str


class InitialStateSpec(BaseModel):
    """Pre-configuration applied when the scenario loads (doc §44)."""

    model_config = ConfigDict(extra="forbid")

    vlans: list[InitialVlanSpec] = Field(default_factory=list)
    interfaces: list[InitialInterfaceSpec] = Field(default_factory=list)
    hosts: list[InitialHostSpec] = Field(default_factory=list)
    routes: list[InitialRouteSpec] = Field(default_factory=list)
    configuration: list[InitialConfigurationSpec] = Field(default_factory=list)


# --- Grading requirements (deterministic; consumed by the grading engine) ------


class RequirementBase(BaseModel):
    """Common shape of every grading requirement."""

    model_config = ConfigDict(extra="forbid")

    id: str
    category: str = Field(min_length=1)
    points: int = Field(gt=0)
    description: str | None = None

    @field_validator("id")
    @classmethod
    def _non_empty_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("requirement id must not be empty")
        return value.strip()


class VLANExistsRequirement(RequirementBase):
    type: Literal["vlan_exists"] = "vlan_exists"
    device: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)
    name: str | None = None  # when set, the VLAN name must match too


class VLANNameRequirement(RequirementBase):
    type: Literal["vlan_name"] = "vlan_name"
    device: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)
    name: str = Field(min_length=1)


class InterfaceModeRequirement(RequirementBase):
    type: Literal["interface_mode"] = "interface_mode"
    device: str
    interface: str
    mode: Literal["access", "trunk"]

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class AccessVlanRequirement(RequirementBase):
    type: Literal["access_vlan"] = "access_vlan"
    device: str
    interface: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class TrunkNativeVlanRequirement(RequirementBase):
    type: Literal["trunk_native_vlan"] = "trunk_native_vlan"
    device: str
    interface: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class TrunkAllowedVlansRequirement(RequirementBase):
    type: Literal["trunk_allowed_vlans"] = "trunk_allowed_vlans"
    device: str
    interface: str
    vlans: list[int] = Field(min_length=1)

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("vlans")
    @classmethod
    def _valid_ids(cls, value: list[int]) -> list[int]:
        for vlan_id in value:
            if not MIN_VLAN <= vlan_id <= MAX_VLAN:
                raise ValueError(f"VLAN id {vlan_id} outside {MIN_VLAN}-{MAX_VLAN}")
        return value


class IpAddressRequirement(RequirementBase):
    type: Literal["ip_address"] = "ip_address"
    device: str
    interface: str
    address: IPv4Address
    prefix: int = Field(ge=0, le=32)

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class HostGatewayRequirement(RequirementBase):
    type: Literal["host_gateway"] = "host_gateway"
    device: str
    gateway: IPv4Address


class HostIpRequirement(RequirementBase):
    """IPv4 addressing on an end-host interface."""

    type: Literal["host_ip"] = "host_ip"
    device: str
    interface: str
    address: IPv4Address
    prefix: int = Field(ge=0, le=32)

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class SubinterfaceEncapsulationRequirement(RequirementBase):
    """802.1Q encapsulation VLAN on a router subinterface."""

    type: Literal["subinterface_encapsulation"] = "subinterface_encapsulation"
    device: str
    interface: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class StaticRouteRequirement(RequirementBase):
    """A static route on a router, in use in its routing table.

    ``without`` names one end of a cable and makes it a backup route: in use
    once that cable is gone, and not before.
    """

    type: Literal["static_route"] = "static_route"
    device: str
    network: IPv4Network
    next_hop: IPv4Address
    without: EndpointSpec | None = None


class ConnectivityRequirement(RequirementBase):
    """One device can reach another, however the student achieved it.

    With ``without``, one end of a cable, it has to work with that cable gone.
    With ``ipv6``, the ping goes to the destination's global IPv6 address.
    """

    type: Literal["connectivity"] = "connectivity"
    source: str
    destination: str
    without: EndpointSpec | None = None
    ipv6: bool = False


class DhcpClientRequirement(RequirementBase):
    """A host that got its address from DHCP, with the right settings."""

    type: Literal["dhcp_client"] = "dhcp_client"
    device: str
    first_address: IPv4Address
    last_address: IPv4Address
    gateway: IPv4Address
    dns_server: IPv4Address | None = None
    server: str | None = None  # the router the lease must come from

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.last_address < self.first_address:
            raise ValueError("last_address is below first_address")
        return self


class OspfNeighborRequirement(RequirementBase):
    """Two routers that are OSPF neighbours."""

    type: Literal["ospf_neighbor"] = "ospf_neighbor"
    device: str
    neighbor: str


class OspfRouteRequirement(RequirementBase):
    """A router that learned a network by OSPF, optionally by one path only."""

    type: Literal["ospf_route"] = "ospf_route"
    device: str
    network: IPv4Network
    next_hop: IPv4Address | None = None
    inter_area: bool | None = None  # True: from another area (O IA); False: its own (O)


class OspfAreaRequirement(RequirementBase):
    """Interfaces of a router that take part in OSPF in these areas."""

    type: Literal["ospf_area"] = "ospf_area"
    device: str
    areas: dict[str, int] = Field(min_length=1)  # interface -> area

    @field_validator("areas", mode="after")
    @classmethod
    def _canonical(cls, value: dict[str, int]) -> dict[str, int]:
        try:
            return {canonical_interface_name(name): area for name, area in value.items()}
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class OspfPassiveRequirement(RequirementBase):
    """An interface that OSPF advertises without looking for neighbours."""

    type: Literal["ospf_passive"] = "ospf_passive"
    device: str
    interface: str

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class StpRootRequirement(RequirementBase):
    """A switch that was made the spanning-tree root of a VLAN."""

    type: Literal["stp_root"] = "stp_root"
    device: str
    vlan_id: int = Field(ge=MIN_VLAN, le=MAX_VLAN)


class StpEdgeRequirement(RequirementBase):
    """A switch port for a host: PortFast, and BPDU guard against switches."""

    type: Literal["stp_edge"] = "stp_edge"
    device: str
    interface: str

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class EtherChannelRequirement(RequirementBase):
    """Ports of a switch that work as one link, by a given protocol if named."""

    type: Literal["etherchannel"] = "etherchannel"
    device: str
    interfaces: list[str] = Field(min_length=2)
    protocol: Literal["lacp", "pagp", "static"] | None = None

    @field_validator("interfaces", mode="after")
    @classmethod
    def _canonical(cls, value: list[str]) -> list[str]:
        try:
            return [canonical_interface_name(name) for name in value]
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class PortSecurityRequirement(RequirementBase):
    """A switch port with port security; what is left out is not graded."""

    type: Literal["port_security"] = "port_security"
    device: str
    interface: str
    maximum: int | None = Field(default=None, ge=1)
    violation: Literal["protect", "restrict", "shutdown"] | None = None
    sticky: bool | None = None
    host: str | None = None  # the one whose address is configured by hand

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class NatSourceRequirement(RequirementBase):
    """The address ``destination`` sees traffic from ``source`` come from."""

    type: Literal["nat_source"] = "nat_source"
    source: str
    destination: str
    first_address: IPv4Address
    last_address: IPv4Address | None = None  # None: only the first one

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.last_address is not None and self.last_address < self.first_address:
            raise ValueError("last_address is below first_address")
        return self


class NatPublishedRequirement(RequirementBase):
    """A host that can be reached from outside at a translated address."""

    type: Literal["nat_published"] = "nat_published"
    source: str
    destination: str
    address: IPv4Address


class RemoteAccessRequirement(RequirementBase):
    """Signing in to a router or switch by SSH or telnet works, or is refused.

    Refused means refused by the vty lines while the device still answers, so
    that cutting it off does not count as protecting it.
    """

    type: Literal["remote_access"] = "remote_access"
    source: str
    destination: str
    address: IPv4Address
    protocol: Literal["ssh", "telnet"]
    allowed: bool = True
    username: str | None = None


class DeviceHardeningRequirement(RequirementBase):
    """Settings that protect a router or switch; what is left out is not graded."""

    type: Literal["device_hardening"] = "device_hardening"
    device: str
    enable_secret: bool | None = None
    password_encryption: bool | None = None
    console_login: bool | None = None
    ssh_version: Literal[2] | None = None


class Ipv6AddressRequirement(RequirementBase):
    """An interface has this global IPv6 address, this link-local one, or both."""

    type: Literal["ipv6_address"] = "ipv6_address"
    device: str
    interface: str
    address: IPv6Interface | None = None
    link_local: IPv6Address | None = None

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.address is None and self.link_local is None:
            raise ValueError("give address, link_local or both")
        return self


class Ipv6RouteRequirement(RequirementBase):
    """A static IPv6 route, in use. ``interface`` and ``next_hop`` are checked if given."""

    type: Literal["ipv6_route"] = "ipv6_route"
    device: str
    network: IPv6Network
    interface: str | None = None
    next_hop: IPv6Address | None = None

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class NtpRequirement(RequirementBase):
    """``device`` takes its time from ``server``, and is synchronized through it."""

    type: Literal["ntp"] = "ntp"
    device: str
    server: IPv4Address


class SyslogRequirement(RequirementBase):
    """``device`` sends logs of ``level`` and more severe to ``host``, and they arrive."""

    type: Literal["syslog"] = "syslog"
    device: str
    host: IPv4Address
    level: Literal[
        "emergencies", "alerts", "critical", "errors",
        "warnings", "notifications", "informational", "debugging",
    ]


class SnmpRequirement(RequirementBase):
    """A community: the managers in ``allowed`` can read with it, those in ``denied`` cannot.

    Communities in ``removed``, such as an old ``public``, must be gone.
    """

    type: Literal["snmp"] = "snmp"
    device: str
    community: str
    access: Literal["ro", "rw"] = "ro"
    allowed: list[str] = Field(default_factory=list)
    denied: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)


class DiscoveryRequirement(RequirementBase):
    """CDP or LLDP: ``device`` lists these neighbors, and these devices do not list it."""

    type: Literal["discovery"] = "discovery"
    device: str
    protocol: Literal["cdp", "lldp"]
    sees: list[str] = Field(default_factory=list)
    hidden_from: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _something_to_check(self) -> DiscoveryRequirement:
        if not self.sees and not self.hidden_from:
            raise ValueError("give sees, hidden_from or both")
        return self


class DhcpSnoopingRequirement(RequirementBase):
    """DHCP snooping on a switch for these VLANs, with exactly these ports trusted.

    ``untrusted`` names ports that must stay untrusted, such as access ports.
    """

    type: Literal["dhcp_snooping"] = "dhcp_snooping"
    device: str
    vlans: list[int] = Field(min_length=1)
    trusted: list[str] = Field(default_factory=list)
    untrusted: list[str] = Field(default_factory=list)

    @field_validator("trusted", "untrusted", mode="after")
    @classmethod
    def _canonical(cls, value: list[str]) -> list[str]:
        try:
            return [canonical_interface_name(name) for name in value]
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class ArpInspectionRequirement(RequirementBase):
    """Dynamic ARP inspection on a switch for these VLANs, with these ports trusted or not."""

    type: Literal["arp_inspection"] = "arp_inspection"
    device: str
    vlans: list[int] = Field(min_length=1)
    trusted: list[str] = Field(default_factory=list)
    untrusted: list[str] = Field(default_factory=list)

    @field_validator("trusted", "untrusted", mode="after")
    @classmethod
    def _canonical(cls, value: list[str]) -> list[str]:
        try:
            return [canonical_interface_name(name) for name in value]
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class HsrpRequirement(RequirementBase):
    """An HSRP group on a router interface, and the router's role in it.

    ``priority``, ``preempt`` and ``state`` are checked only if given.
    """

    type: Literal["hsrp"] = "hsrp"
    device: str
    interface: str
    group: int = Field(ge=0, le=255)
    virtual_ip: IPv4Address
    priority: int | None = Field(default=None, ge=0, le=255)
    preempt: bool | None = None
    state: Literal["active", "standby"] | None = None

    @field_validator("interface", mode="after")
    @classmethod
    def _canonical(cls, value: str) -> str:
        try:
            return canonical_interface_name(value)
        except Exception as exc:
            raise ValueError(str(exc)) from exc


class Ipv6AutoconfigRequirement(RequirementBase):
    """A host made itself an address in ``network`` by SLAAC."""

    type: Literal["ipv6_autoconfig"] = "ipv6_autoconfig"
    device: str
    network: IPv6Network


def parse_traffic(value: str) -> tuple[str, int | None]:
    """``icmp`` -> ``("icmp", None)``; ``tcp/80`` -> ``("tcp", 80)``."""
    protocol, slash, port = value.partition("/")
    if value == "icmp":
        return protocol, None
    if protocol in ("tcp", "udp") and slash and port.isdecimal() and 1 <= int(port) <= 65535:
        return protocol, int(port)
    raise ValueError(f"traffic {value!r} must be icmp, tcp/<port> or udp/<port>")


class AccessPolicyRequirement(RequirementBase):
    """Access lists stop some traffic between two devices and spare the rest."""

    type: Literal["access_policy"] = "access_policy"
    source: str
    destination: str
    deny: list[str] = Field(min_length=1)
    allow: list[str] = Field(default_factory=list)

    @field_validator("deny", "allow")
    @classmethod
    def _valid_traffic(cls, value: list[str]) -> list[str]:
        for traffic in value:
            parse_traffic(traffic)
        return value


Requirement = Annotated[
    VLANExistsRequirement
    | VLANNameRequirement
    | InterfaceModeRequirement
    | AccessVlanRequirement
    | TrunkNativeVlanRequirement
    | TrunkAllowedVlansRequirement
    | IpAddressRequirement
    | HostGatewayRequirement
    | HostIpRequirement
    | SubinterfaceEncapsulationRequirement
    | StaticRouteRequirement
    | ConnectivityRequirement
    | AccessPolicyRequirement
    | DhcpClientRequirement
    | OspfNeighborRequirement
    | OspfRouteRequirement
    | OspfPassiveRequirement
    | StpRootRequirement
    | StpEdgeRequirement
    | EtherChannelRequirement
    | PortSecurityRequirement
    | NatSourceRequirement
    | NatPublishedRequirement
    | RemoteAccessRequirement
    | DeviceHardeningRequirement
    | Ipv6AddressRequirement
    | Ipv6RouteRequirement
    | Ipv6AutoconfigRequirement
    | HsrpRequirement
    | DhcpSnoopingRequirement
    | ArpInspectionRequirement
    | DiscoveryRequirement
    | OspfAreaRequirement
    | NtpRequirement
    | SyslogRequirement
    | SnmpRequirement,
    Field(discriminator="type"),
]


class GradingSpec(BaseModel):
    """Author-decided weighting (doc §23); requirements must sum to ``total``."""

    model_config = ConfigDict(extra="forbid")

    total: int = Field(default=100, gt=0)


# --- Verification (reserved; the connectivity engine lands with Phase 3) -------


class ConnectivityCheckSpec(BaseModel):
    """A connectivity verification the student (or tests) may run later."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["connectivity"] = "connectivity"
    source: str
    destination: str
    expected: bool


VerificationCheck = Annotated[ConnectivityCheckSpec, Field(discriminator="type")]


# --- Scenario root --------------------------------------------------------------


class Scenario(BaseModel):
    """A complete declarative scenario specification."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=SCENARIO_ID_PATTERN)
    title: str = Field(min_length=1)
    version: int = Field(default=1, ge=1)
    difficulty: Difficulty
    metadata: MetadataSpec = Field(default_factory=MetadataSpec)

    topology: TopologySpec
    initial_state: InitialStateSpec | None = None

    objectives: list[str] = Field(default_factory=list)
    requirements: list[Requirement] = Field(min_length=1)
    grading: GradingSpec = Field(default_factory=GradingSpec)
    verification: list[VerificationCheck] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_requirements(self) -> Self:
        ids = [requirement.id for requirement in self.requirements]
        if len(ids) != len(set(ids)):
            duplicates = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"duplicate requirement ids: {', '.join(duplicates)}")
        earned = sum(requirement.points for requirement in self.requirements)
        if earned != self.grading.total:
            raise ValueError(
                f"requirement points sum to {earned}, but grading.total is "
                f"{self.grading.total}"
            )
        return self

    @property
    def points_by_category(self) -> dict[str, int]:
        """Total points available per assessment category."""
        totals: dict[str, int] = {}
        for requirement in self.requirements:
            totals[requirement.category] = (
                totals.get(requirement.category, 0) + requirement.points
            )
        return totals
