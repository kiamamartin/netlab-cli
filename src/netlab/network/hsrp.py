"""HSRP election: which router answers a group's virtual address.

NetLab keeps no timeline, so the election is the one routers make when they
come up together: the highest priority wins, then the highest interface
address. ``preempt`` is shown and graded, but cannot change the outcome here.
A router takes part only while its interface is up and has an address.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address

from netlab.devices.base import Device
from netlab.devices.interface import Interface
from netlab.devices.router import Router
from netlab.network.state import NetworkState
from netlab.network.switching import _segment


@dataclass(frozen=True)
class Member:
    """A router interface in a standby group."""

    router: Router
    interface: Interface
    priority: int
    preempt: bool
    virtual_ip: IPv4Address | None

    @property
    def rank(self) -> tuple[int, IPv4Address]:
        assert self.interface.ip_address is not None
        return self.priority, self.interface.ip_address


def _member(state: NetworkState, device: Device, interface: Interface, group: int) -> Member | None:
    settings = interface.standby.get(group)
    if (
        settings is None
        or not isinstance(device, Router)
        or interface.ip_address is None
        or not state.interface_is_up(device.node_id, interface.name)
    ):
        return None
    return Member(device, interface, settings.priority, settings.preempt, settings.ip)


def members(state: NetworkState, router: Router, interface: Interface, group: int) -> list[Member]:
    """Everyone in the group on this link, best first."""
    found = []
    own = _member(state, router, interface, group)
    if own is not None:
        found.append(own)
        for node_id, name in _segment(state, router, interface):
            other = state.device(node_id)
            member = _member(state, other, other.get_interface(name), group)
            if member is not None:
                found.append(member)
    return sorted(found, key=lambda m: m.rank, reverse=True)


def role(state: NetworkState, router: Router, interface: Interface, group: int) -> str:
    """``Active``, ``Standby``, ``Listen`` or ``Init``, as ``show standby`` says."""
    ranked = members(state, router, interface, group)
    if not any(m.virtual_ip for m in ranked):  # down, no address, or no virtual address
        return "Init"
    position = [m.router.node_id for m in ranked].index(router.node_id)
    return ("Active", "Standby")[position] if position < 2 else "Listen"


def virtual_ip(
    state: NetworkState, router: Router, interface: Interface, group: int
) -> IPv4Address | None:
    """The group's address: typed in here, or learned from the active router."""
    ranked = members(state, router, interface, group)
    own = interface.standby[group].ip if group in interface.standby else None
    return own or next((m.virtual_ip for m in ranked if m.virtual_ip), None)


def answers_virtual(state: NetworkState, device: Device, interface: Interface,
                    address: IPv4Address) -> bool:
    """Whether ``device`` is the active router for ``address`` on this interface."""
    if not isinstance(device, Router):
        return False
    return any(
        virtual_ip(state, device, interface, group) == address
        and role(state, device, interface, group) == "Active"
        for group in interface.standby
    )


__all__ = ["Member", "answers_virtual", "members", "role", "virtual_ip"]
