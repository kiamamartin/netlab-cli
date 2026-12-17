"""Topology model with referential validation and derived operational state."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny, model_validator

from netlab.core.enums import LinkStatus
from netlab.core.errors import (
    DuplicateEndpointError,
    UnknownDeviceError,
    UnknownInterfaceError,
)
from netlab.devices.base import Device
from netlab.devices.interface import canonical_interface_name
from netlab.devices.switch import Switch, modes_agree
from netlab.network.link import Endpoint, Link


@dataclass(frozen=True)
class SecurePort:
    """What port security makes of the addresses heard on a port."""

    allowed: dict[str, str]  # address -> static, sticky or dynamic
    refused: tuple[str, ...]


class Topology(BaseModel):
    """Devices and the links between them, validated for referential integrity.

    Validation is fail-early: every link endpoint must reference an existing
    device interface, and each interface may belong to at most one link.
    """

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    # SerializeAsAny: serialize each device with its *runtime* class. The
    # field is declared as the base Device (topologies mix routers, switches
    # and hosts), and pydantic serializes base-typed fields with the base
    # schema — which silently dropped subclass state such as Switch.vlans and
    # Host.default_gateway from every state dump. Validation is unaffected.
    devices: dict[str, SerializeAsAny[Device]]
    links: list[Link] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate(self) -> Topology:
        for key, device in self.devices.items():
            if key != device.node_id:
                raise ValueError(f"device {device.node_id!r} stored under mismatched key {key!r}")
        used: set[tuple[str, str]] = set()
        for link in self.links:
            for endpoint in (link.source, link.destination):
                device = self.devices.get(endpoint.device)
                if device is None:
                    raise UnknownDeviceError(
                        f"link references unknown device {endpoint.device!r}"
                    )
                if endpoint.interface not in device.interfaces:
                    raise UnknownInterfaceError(
                        f"{endpoint.device}: link references unknown "
                        f"interface {endpoint.interface}"
                    )
                ref = (endpoint.device, endpoint.interface)
                if ref in used:
                    raise DuplicateEndpointError(
                        f"{endpoint.ref} is used by more than one link"
                    )
                used.add(ref)
        return self

    def device(self, hostname: str) -> Device:
        """Return the device; raises :class:`UnknownDeviceError` otherwise.

        Lookups here and below take the scenario's device name
        (``Device.node_id``), which a ``hostname`` command never changes.
        """
        device = self.devices.get(hostname)
        if device is None:
            raise UnknownDeviceError(f"unknown device {hostname!r}")
        return device

    def link_for(self, hostname: str, interface: str) -> Link | None:
        """Return the link attached to the interface, or ``None`` if unconnected."""
        canonical = canonical_interface_name(interface)
        for link in self.links:
            for endpoint in (link.source, link.destination):
                if endpoint.device == hostname and endpoint.interface == canonical:
                    return link
        return None

    def connected_endpoint(self, hostname: str, interface: str) -> Endpoint | None:
        """Return the far end of the attached link, or ``None`` if unconnected."""
        link = self.link_for(hostname, interface)
        if link is None:
            return None
        canonical = canonical_interface_name(interface)
        if link.source.device == hostname and link.source.interface == canonical:
            return link.destination
        return link.source

    def interface_is_up(self, hostname: str, interface: str) -> bool:
        """Derived operational state: link up AND both of its ends admin up.

        Subinterfaces follow their physical parent. This is never stored,
        preventing divergence between administrative and operational state.

        Interfaces without a cable differ: a loopback is up unless shut, and a
        VLAN interface needs its VLAN to exist with at least one live port. A
        port-channel needs a port that is bundled.
        """
        iface = self.device(hostname).get_interface(interface)
        if not iface.admin_enabled:
            return False
        if iface.is_subinterface:
            return self.interface_is_up(hostname, iface.parent or "")
        if iface.channel_number is not None:
            return bool(self.bundled_ports(hostname, iface.channel_number))
        if iface.is_virtual:
            return iface.name.startswith("Loopback") or self._vlan_is_live(
                self.device(hostname), int(iface.name.removeprefix("Vlan"))
            )
        link = self.link_for(hostname, iface.name)
        return self._cable_works(link) and not any(
            self.security_shutdown(end.device, end.interface)
            for end in (link.source, link.destination)  # type: ignore[union-attr]
        )

    def _cable_works(self, link: Link | None) -> bool:
        """Whether a link is up as far as anything but port security goes."""
        if link is None or link.status != LinkStatus.UP:
            return False
        ends = (link.source, link.destination)
        return all(
            self.device(end.device).get_interface(end.interface).admin_enabled for end in ends
        ) and not any(
            out_of_use(end.device, end.interface)
            for end in ends
            for out_of_use in (self.err_disabled, self.suspended)
        )

    def suspended(self, hostname: str, interface: str) -> bool:
        """Whether a port is out of use because it does not match its port-channel."""
        device = self.device(hostname)
        return isinstance(device, Switch) and device.is_suspended(device.get_interface(interface))

    def bundled_ports(self, hostname: str, group: int) -> list[str]:
        """The ports that really form channel ``group``, in order.

        Both ends have to agree on a mode, and all cables have to lead to the
        same group of the same switch. The rest stand alone.
        """
        partner = self._channel_partner(hostname, group)
        if partner is None or self._channel_partner(*partner) != (hostname, group):
            return []
        return [name for name, far in self._agreeing_ports(hostname, group) if far == partner]

    def _channel_partner(self, hostname: str, group: int) -> tuple[str, int] | None:
        return next((far for _name, far in self._agreeing_ports(hostname, group)), None)

    def _agreeing_ports(self, hostname: str, group: int) -> list[tuple[str, tuple[str, int]]]:
        """Working members whose other end agrees, with the switch and group there."""
        device = self.device(hostname)
        found = []
        for name in device.channel_members(group) if isinstance(device, Switch) else ():
            far_end = self.connected_endpoint(hostname, name)
            if far_end is None or not self.interface_is_up(hostname, name):
                continue
            other = self.device(far_end.device).get_interface(far_end.interface)
            mode = device.get_interface(name).channel_mode
            if other.channel_group is not None and modes_agree(mode, other.channel_mode):
                found.append((name, (far_end.device, other.channel_group)))
        return found

    def err_disabled(self, hostname: str, interface: str) -> bool:
        """Whether BPDU guard keeps the port down because a switch is behind it.

        Derived like the rest, so the port recovers once the cause is gone; a
        real one also needs ``shutdown`` and ``no shutdown``.
        """
        device = self.device(hostname)
        port = device.get_interface(interface)
        link = self.link_for(hostname, port.name)
        if not isinstance(device, Switch) or link is None or not device.has_bpdu_guard(port):
            return False
        far_end = self.connected_endpoint(hostname, port.name)
        assert far_end is not None
        other = self.device(far_end.device)
        return (
            isinstance(other, Switch)
            and link.status == LinkStatus.UP
            and port.admin_enabled
            and other.get_interface(far_end.interface).admin_enabled
        )

    # --- Port security -----------------------------------------------------------

    def security_shutdown(self, hostname: str, interface: str) -> bool:
        """Whether port security keeps the port down because of an address behind it.

        Derived like ``err_disabled``, so the port recovers once the cause is gone.
        """
        device = self.device(hostname)
        port = device.get_interface(interface)
        if not port.port_security or port.secure_violation != "shutdown":
            return False
        return bool(self.port_security(hostname, port.name).refused)

    def refuses(self, hostname: str, interface: str, address: str) -> bool:
        """Whether port security drops what ``address`` sends into a port."""
        if not self.device(hostname).get_interface(interface).port_security:
            return False
        return address in self.port_security(hostname, interface).refused

    def port_security(self, hostname: str, interface: str) -> SecurePort:
        """Which of the addresses behind a port may use it.

        Configured addresses come first. The port learns the others, in the
        order of the devices in the lab, until the maximum is reached.
        """
        device = self.device(hostname)
        port = device.get_interface(interface)
        allowed: dict[str, str] = dict(port.secure_addresses)
        if not isinstance(device, Switch) or not device.is_secured(port):
            return SecurePort(allowed, ())
        refused = []
        for address in self._addresses_behind(hostname, port.name):
            if address in allowed:
                continue
            if len(allowed) < port.secure_maximum:
                allowed[address] = "sticky" if port.secure_sticky else "dynamic"
            else:
                refused.append(address)
        return SecurePort(allowed, tuple(refused))

    def _addresses_behind(self, hostname: str, interface: str) -> list[str]:
        """The addresses whose frames arrive at an access port.

        Port security and spanning tree on other ports are left out of it: both
        depend on which ports are up, which is what this helps to decide.
        """
        # Imported here: switching needs the state, which is built on this module.
        from netlab.network.switching import _incoming_vlan, _knows, _tag

        found: set[tuple[str, str]] = set()
        waiting: list[tuple[str, str, int | None]] = [(hostname, interface, None)]
        seen: set[tuple[str, int]] = set()
        while waiting:
            node, name, tag = waiting.pop()
            far_end = self.connected_endpoint(node, name)
            if far_end is None or not self._cable_works(self.link_for(node, name)):
                continue
            receiver = self.device(far_end.device)
            entry = receiver.get_interface(far_end.interface)
            if not isinstance(receiver, Switch):
                if tag is None or any(
                    sub.parent == entry.name and sub.encapsulation_vlan == tag
                    for sub in receiver.interfaces.values()
                ):
                    found.add((receiver.node_id, entry.name))
                continue
            vlan = _incoming_vlan(entry, tag)
            if (
                vlan is None
                or receiver.node_id == hostname
                or (receiver.node_id, vlan) in seen
                or not _knows(receiver, vlan)
            ):
                continue
            seen.add((receiver.node_id, vlan))
            svi = receiver.interfaces.get(f"Vlan{vlan}")
            if svi is not None and svi.admin_enabled:
                found.add((receiver.node_id, svi.name))
            waiting.extend(
                (receiver.node_id, port.name, _tag(port, vlan))
                for port in receiver.interfaces.values()
                if not port.is_virtual and port.name != entry.name and port.carries_vlan(vlan)
            )
        order = list(self.devices)
        return [
            self.device(node).mac_address(name)
            for node, name in sorted(found, key=lambda place: (order.index(place[0]), place[1]))
        ]

    def _vlan_is_live(self, device: Device, vlan_id: int) -> bool:
        return (
            isinstance(device, Switch)
            and vlan_id in device.vlans
            and any(
                not port.is_virtual
                and port.carries_vlan(vlan_id)
                and self.interface_is_up(device.node_id, port.name)
                for port in device.interfaces.values()
            )
        )
