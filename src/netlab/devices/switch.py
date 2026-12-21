"""Switch model with a VLAN database (doc §15)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from ipaddress import IPv4Address
from typing import Literal

from pydantic import Field, model_validator

from netlab.core.enums import DeviceType, SwitchportMode
from netlab.core.errors import DuplicateVlanError, InvalidOperationError, UnknownVlanError
from netlab.devices.acl import AccessList
from netlab.devices.base import Device
from netlab.devices.discovery import Discovery
from netlab.devices.interface import Interface, validate_vlan_id
from netlab.devices.management import Management
from netlab.devices.monitoring import Monitoring
from netlab.devices.vlan import VLAN

# Mode of ``channel-group`` -> protocol that negotiates the bundle.
CHANNEL_PROTOCOLS = {
    "active": "LACP", "passive": "LACP", "desirable": "PAgP", "auto": "PAgP", "on": "-",
}
_ASKING = ("active", "desirable")  # one side has to; the other may only answer
# Settings a port-channel and its members have in common.
_SHARED = (
    "switchport_mode", "access_vlan", "native_vlan", "allowed_vlans", "trunk_encapsulation",
    "admin_enabled",
)


def modes_agree(one: str | None, other: str | None) -> bool:
    """Whether two ports with these channel modes form a bundle."""
    if one is None or other is None or CHANNEL_PROTOCOLS[one] != CHANNEL_PROTOCOLS[other]:
        return False
    return one == "on" or one in _ASKING or other in _ASKING


class Switch(Device):
    """A Layer-2 switch. Every switch starts with VLAN 1 (name ``default``)."""

    device_type: DeviceType = DeviceType.SWITCH
    vlans: dict[int, VLAN] = Field(default_factory=lambda: {1: VLAN(id=1, name="default")})

    # Spanning tree
    stp_mode: Literal["pvst", "rapid-pvst"] = "pvst"
    stp_priorities: dict[int, int] = Field(default_factory=dict)  # by VLAN; others: 32768
    portfast_default: bool = False
    bpduguard_default: bool = False
    management: Management = Management()
    # Where the switch sends its own traffic for other networks: NTP, syslog, SSH replies
    default_gateway: IPv4Address | None = None
    discovery: Discovery = Discovery()  # CDP and LLDP
    monitoring: Monitoring = Monitoring()  # NTP, syslog and SNMP
    # DHCP snooping: on for the switch, and for which VLANs. Both are needed.
    dhcp_snooping: bool = False
    dhcp_snooping_vlans: set[int] = Field(default_factory=set)
    dhcp_snooping_option82: bool = True  # shown and saved; changes nothing here
    # Dynamic ARP inspection: the VLANs, and extra checks (shown and saved only)
    arp_inspection_vlans: set[int] = Field(default_factory=set)
    arp_inspection_validate: tuple[str, ...] = ()
    # Standard and extended lists, for access-class on the vty lines.
    access_lists: dict[str, AccessList] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_vlans(self) -> Switch:
        for vlan_id, vlan in self.vlans.items():
            if vlan_id != vlan.id:
                raise ValueError(f"VLAN {vlan.id} stored under mismatched key {vlan_id}")
        if 1 not in self.vlans:
            raise ValueError("a switch must always contain VLAN 1")
        return self

    def is_portfast(self, port: Interface) -> bool:
        """Whether PortFast is on; a trunk ignores it."""
        if port.switchport_mode is SwitchportMode.TRUNK:
            return False
        return self.portfast_default if port.portfast is None else port.portfast

    def has_bpdu_guard(self, port: Interface) -> bool:
        """Set on the port, or by the default for PortFast ports."""
        if port.bpduguard is None:
            return self.bpduguard_default and self.is_portfast(port)
        return port.bpduguard

    @staticmethod
    def is_secured(port: Interface) -> bool:
        """Whether port security works on ``port``: only on an access port by itself."""
        return (
            port.port_security
            and port.switchport_mode is SwitchportMode.ACCESS
            and port.channel_group is None
        )

    # --- EtherChannel ------------------------------------------------------------

    @property
    def channel_groups(self) -> list[int]:
        numbers = (port.channel_number for port in self.interfaces.values())
        return sorted(number for number in numbers if number is not None)

    def channel_members(self, group: int) -> list[str]:
        """The ports configured for ``group``, whether or not they are bundled."""
        return sorted(
            (name for name, port in self.interfaces.items() if port.channel_group == group),
            key=lambda name: [int(number) for number in re.findall(r"\d+", name)],
        )

    def channel_of(self, port: Interface) -> Interface | None:
        """The port-channel interface ``port`` belongs to."""
        if port.channel_group is None:
            return None
        return self.interfaces.get(f"Port-channel{port.channel_group}")

    def join_channel(self, port: Interface, group: int, mode: str) -> None:
        """Put ``port`` in ``group``; the first one gives a new port-channel its settings."""
        name = f"Port-channel{group}"
        if name not in self.interfaces:
            channel = Interface(name=name)
            self._copy_shared(port, channel, _SHARED)
            self.add_interface(channel)
        port.channel_group = group
        port.channel_mode = mode  # type: ignore[assignment]

    def is_suspended(self, port: Interface) -> bool:
        """Whether a member is kept out because its settings differ from the bundle's."""
        channel = self.channel_of(port)
        if channel is None:
            return False

        def carried(interface: Interface) -> tuple[object, ...]:
            if interface.switchport_mode is SwitchportMode.TRUNK:
                return True, interface.native_vlan, interface.allowed_vlans
            return False, interface.access_vlan

        return carried(port) != carried(channel)

    def shared_settings(self, channel: Interface) -> dict[str, object]:
        return {name: getattr(channel, name) for name in _SHARED}

    def pass_on(self, channel: Interface, before: dict[str, object]) -> None:
        """Give the members what changed on their port-channel since ``before``."""
        changed = [name for name in _SHARED if getattr(channel, name) != before[name]]
        for name in self.channel_members(channel.channel_number or 0):
            self._copy_shared(channel, self.interfaces[name], changed)

    @staticmethod
    def _copy_shared(source: Interface, target: Interface, names: Iterable[str]) -> None:
        for name in names:
            value = getattr(source, name)
            setattr(target, name, set(value) if isinstance(value, set) else value)

    # --- VLANs -------------------------------------------------------------------

    def create_vlan(self, vlan_id: int, name: str | None = None) -> VLAN:
        """Create a VLAN; raises :class:`DuplicateVlanError` if it already exists."""
        validate_vlan_id(vlan_id)
        if vlan_id in self.vlans:
            raise DuplicateVlanError(f"{self.hostname}: VLAN {vlan_id} already exists")
        vlan = VLAN(id=vlan_id, name=name or "")
        self.vlans[vlan_id] = vlan
        return vlan

    def get_vlan(self, vlan_id: int) -> VLAN:
        """Return the VLAN; raises :class:`UnknownVlanError` if it does not exist."""
        validate_vlan_id(vlan_id)
        vlan = self.vlans.get(vlan_id)
        if vlan is None:
            raise UnknownVlanError(f"{self.hostname}: VLAN {vlan_id} does not exist")
        return vlan

    def delete_vlan(self, vlan_id: int) -> None:
        """Delete a VLAN if it exists; ports assigned to it keep the assignment."""
        validate_vlan_id(vlan_id)
        if vlan_id == 1:
            raise InvalidOperationError("Default VLAN 1 may not be deleted.")
        self.vlans.pop(vlan_id, None)

    def set_vlan_name(self, vlan_id: int, name: str) -> VLAN:
        """Rename an existing VLAN."""
        vlan = self.get_vlan(vlan_id)
        vlan.name = name
        return vlan
