"""Topology model with referential validation and derived operational state."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny, model_validator

from netlab.core.enums import LinkStatus
from netlab.core.errors import (
    DuplicateEndpointError,
    UnknownDeviceError,
    UnknownInterfaceError,
)
from netlab.devices.base import Device
from netlab.devices.interface import canonical_interface_name
from netlab.devices.switch import Switch
from netlab.network.link import Endpoint, Link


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
        VLAN interface needs its VLAN to exist with at least one live port.
        """
        iface = self.device(hostname).get_interface(interface)
        if not iface.admin_enabled:
            return False
        if iface.is_subinterface:
            return self.interface_is_up(hostname, iface.parent or "")
        if iface.is_virtual:
            return iface.name.startswith("Loopback") or self._vlan_is_live(
                self.device(hostname), int(iface.name.removeprefix("Vlan"))
            )
        link = self.link_for(hostname, iface.name)
        if link is None or link.status != LinkStatus.UP:
            return False
        ends = (link.source, link.destination)
        return all(
            self.device(end.device).get_interface(end.interface).admin_enabled for end in ends
        ) and not any(self.err_disabled(end.device, end.interface) for end in ends)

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
