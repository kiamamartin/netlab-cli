"""Switch model with a VLAN database (doc §15)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from netlab.core.enums import DeviceType, SwitchportMode
from netlab.core.errors import DuplicateVlanError, InvalidOperationError, UnknownVlanError
from netlab.devices.base import Device
from netlab.devices.interface import Interface, validate_vlan_id
from netlab.devices.vlan import VLAN


class Switch(Device):
    """A Layer-2 switch. Every switch starts with VLAN 1 (name ``default``)."""

    device_type: DeviceType = DeviceType.SWITCH
    vlans: dict[int, VLAN] = Field(default_factory=lambda: {1: VLAN(id=1, name="default")})

    # Spanning tree
    stp_mode: Literal["pvst", "rapid-pvst"] = "pvst"
    stp_priorities: dict[int, int] = Field(default_factory=dict)  # by VLAN; others: 32768
    portfast_default: bool = False
    bpduguard_default: bool = False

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
