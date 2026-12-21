"""Layer-3 and configuration verification renderers (doc §26)."""

from __future__ import annotations

from ipaddress import IPv4Network
from typing import Any

from netlab.devices.base import Device
from netlab.devices.host import Host, Server
from netlab.devices.router import Router
from netlab.devices.switch import Switch
from netlab.network.ospf import OspfRoute
from netlab.network.routing import connected_networks, routing_table
from netlab.network.state import NetworkState


def _prefix_to_mask(prefix: int) -> str:
    """Convert a prefix length to a dotted-decimal mask (``24`` -> ``255.255.255.0``)."""
    bits = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF if prefix else 0
    return ".".join(str((bits >> shift) & 0xFF) for shift in (24, 16, 8, 0))


def _config_lines(device: Device, state: NetworkState | None = None) -> list[str]:
    """The canonical configuration lines describing a device's state.

    Shared by ``show running-config`` and ``show startup-config`` so both
    render the same configuration language. ``state`` adds what port security has
    learned as sticky, which a saved configuration does not know.
    """
    # Here, because netlab.ios imports this module.
    from netlab.ios import (
        arp_inspection,
        dhcp_snooping,
        discovery,
        etherchannel,
        hsrp,
        ipv6,
        management,
        monitoring,
        port_security,
        stp,
    )

    managed = isinstance(device, Router | Switch)
    encrypted = managed and device.management.password_encryption  # type: ignore[union-attr]
    lines = ["service password-encryption"] if encrypted else []
    lines.append(f"hostname {device.hostname}")
    if managed:
        lines.extend(management.global_config_lines(device))
        lines.extend(discovery.global_config_lines(device))
        lines.extend(monitoring.global_config_lines(device))
    lines.extend(ipv6.global_config_lines(device))
    if isinstance(device, Switch):
        lines.extend(stp.config_lines(device))
        lines.extend(dhcp_snooping.global_config_lines(device))
        lines.extend(arp_inspection.global_config_lines(device))
    # Port-channels come first, so that a pasted configuration keeps what differs
    # between one and its members.
    names = sorted(device.interface_names, key=lambda name: not name.startswith("Port-channel"))
    for name in names:
        interface = device.get_interface(name)
        lines.append(f"interface {name}")
        if interface.description:
            lines.append(f" description {interface.description}")
        if not interface.admin_enabled:
            lines.append(" shutdown")
        # 'negotiate' is the default: real IOS omits it from the config. It comes
        # before the mode because Catalyst switches need that order.
        if interface.trunk_encapsulation.value != "negotiate":
            lines.append(
                f" switchport trunk encapsulation {interface.trunk_encapsulation.value}"
            )
        if interface.switchport_mode.value != "none":
            lines.append(f" switchport mode {interface.switchport_mode.value}")
            if interface.switchport_mode.value == "access" and interface.access_vlan != 1:
                lines.append(f" switchport access vlan {interface.access_vlan}")
            if interface.switchport_mode.value == "trunk":
                lines.append(f" switchport trunk native vlan {interface.native_vlan}")
                from netlab.devices.interface import ALL_VLANS, format_vlan_list

                if set(interface.allowed_vlans) != set(ALL_VLANS):
                    vlans = format_vlan_list(interface.allowed_vlans)
                    lines.append(f" switchport trunk allowed vlan {vlans}")
        if managed:
            lines.extend(discovery.interface_config_lines(interface))
        if isinstance(device, Switch):
            lines.extend(port_security.interface_config_lines(device, interface, state))
            lines.extend(dhcp_snooping.interface_config_lines(interface))
            lines.extend(arp_inspection.interface_config_lines(interface))
        if isinstance(device, Host) and device.uses_dhcp:
            lines.append(" ip address dhcp")
        elif interface.has_ip:
            mask = _prefix_to_mask(interface.prefix_length or 0)
            lines.append(f" ip address {interface.ip_address} {mask}")
        lines.extend(ipv6.interface_config_lines(device, interface))
        if interface.encapsulation_vlan is not None:
            lines.append(f" encapsulation dot1q {interface.encapsulation_vlan}")
        for direction, applied in (
            ("in", interface.access_group_in),
            ("out", interface.access_group_out),
        ):
            if applied is not None:
                lines.append(f" ip access-group {applied} {direction}")
        lines.extend(f" ip helper-address {address}" for address in interface.helper_addresses)
        lines.extend(hsrp.interface_config_lines(interface))
        if interface.nat is not None:
            lines.append(f" ip nat {interface.nat}")
        if interface.ospf_cost is not None:
            lines.append(f" ip ospf cost {interface.ospf_cost}")
        if isinstance(device, Switch):
            lines.extend(stp.interface_config_lines(interface))
            lines.extend(etherchannel.interface_config_lines(interface))
    if isinstance(device, Host) and device.default_gateway and not device.uses_dhcp:
        lines.append(f"ip default-gateway {device.default_gateway}")
    if isinstance(device, Host) and device.ipv6_gateway is not None:
        lines.append(f"ipv6 default-gateway {str(device.ipv6_gateway).upper()}")
    if isinstance(device, Router):
        # Imported here: netlab.ios imports this module.
        from netlab.ios import dhcp, nat, ospf
        from netlab.ios.acl import config_lines

        lines.extend(ospf.config_lines(device))
        for route in device.static_routes:
            line = f"ip route {route.network.network_address} {route.network.netmask}"
            distance = f" {route.distance}" if route.distance != 1 else ""
            lines.append(f"{line} {route.next_hop}{distance}")
        lines.extend(ipv6.route_config_lines(device))
        lines.extend(dhcp.config_lines(device))
        for access_list in device.access_lists.values():
            lines.extend(config_lines(access_list))
        lines.extend(nat.config_lines(device))
    if isinstance(device, Switch):
        from netlab.ios.acl import config_lines

        for access_list in device.access_lists.values():
            lines.extend(config_lines(access_list))
    if managed:
        lines.extend(management.line_config_lines(device))
    return lines


def _device_from_snapshot(snapshot: dict[str, Any]) -> Device | None:
    """Reconstruct a device from a stored :class:`Config` snapshot dict."""
    device_type = snapshot.get("device_type")
    cls = {"router": Router, "switch": Switch, "pc": Host, "server": Server}.get(device_type)
    if cls is None:
        return None
    return cls.model_validate(snapshot)


def _interface_status(state: NetworkState, device: Device, name: str) -> tuple[str, str]:
    """``(status, protocol)`` as every interface listing reports them."""
    if state.interface_is_up(device.node_id, name):
        return "up", "up"
    if not device.get_interface(name).admin_enabled:
        return "administratively down", "down"
    return "down", "down"


def show_interfaces(state: NetworkState, device: Device, only: str | None = None) -> str:
    """Render ``show interfaces [name]``.

    Real devices also print counters, hardware addresses and speeds. The
    simulator has none of those, so they are left out rather than invented.
    """
    blocks: list[str] = []
    for name in [only] if only is not None else device.interface_names:
        interface = device.get_interface(name)
        status, protocol = _interface_status(state, device, name)
        head = f"{interface.name} is {status}, line protocol is {protocol}"
        if isinstance(device, Switch):
            reason = {"up": "connected", "down": "notconnect"}.get(status, "disabled")
            if state.topology.err_disabled(
                device.node_id, name
            ) or state.topology.security_shutdown(device.node_id, name):
                reason = "err-disabled"
            elif state.topology.suspended(device.node_id, name) and status == "down":
                reason = "suspended"
            head += f" ({reason})"
        lines = [head]
        if not interface.is_virtual or interface.name.startswith("Vlan"):
            lines.append(f"  Hardware address is {device.mac_address(name)}")
        if interface.description:
            lines.append(f"  Description: {interface.description}")
        if isinstance(device, Switch) and interface.channel_number is not None:
            members = state.topology.bundled_ports(device.node_id, interface.channel_number)
            if members:
                names = " ".join(device.get_interface(member).short_name for member in members)
                lines.append(f"  Members in this channel: {names}")
        if interface.has_ip:
            lines.append(f"  Internet address is {interface.cidr}")
        if interface.encapsulation_vlan is not None:
            lines.append(
                f"  Encapsulation 802.1Q Virtual LAN, Vlan ID {interface.encapsulation_vlan}"
            )
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


def show_ip_interface_brief(state: NetworkState, device: Device) -> str:
    """Render ``show ip interface brief``.

    The interface column is sized from the widest name actually present, so
    long interface names (``TenGigabitEthernet0/0/0.255``) cannot shift the
    remaining columns the way a hard-coded 21-character column would.
    """
    rows: list[tuple[str, str, str, str]] = []
    width = len("Interface")
    for name in device.interface_names:
        interface = device.get_interface(name)
        width = max(width, len(interface.short_name))
        address = interface.cidr if interface.has_ip else "unassigned"
        status, protocol = _interface_status(state, device, name)
        rows.append((interface.short_name, address, status, protocol))
    lines = [
        f"{'Interface':<{width}} {'IP-Address/Mask':<19} "
        f"{'Status':<19} Protocol",
        f"{'-' * width} {'-' * 19} {'-' * 19} ---------",
    ]
    for short_name, address, status, protocol in rows:
        lines.append(
            f"{short_name:<{width}} {address:<19} {status:<19} {protocol}"
        )
    return "\n".join(lines)


def _major_network(network: IPv4Network) -> IPv4Network:
    """The class A, B or C network IOS lists ``network`` under."""
    first = int(network.network_address) >> 24
    prefix = 8 if first < 128 else 16 if first < 192 else 24
    return network if network.prefixlen <= prefix else network.supernet(new_prefix=prefix)


def show_ip_route(state: NetworkState, router: Router) -> str:
    """Render ``show ip route``: only the routes in use, grouped as IOS does."""
    table: dict[IPv4Network, tuple[str, list[str]]] = {}
    for interface, network in connected_networks(state, router):
        where = [f"is directly connected, {interface.name}"]
        table.setdefault(network, ("C", []))[1].extend(where)
        if network.prefixlen < 32:
            table[IPv4Network(f"{interface.ip_address}/32")] = ("L", where)
    default = ""
    learned = False
    for route in routing_table(state, router):
        if isinstance(route, OspfRoute):
            learned = True
            code = "O*E2" if route.external else "O IA" if route.inter_area else "O"
            way = f"[{route.distance}/{route.metric}] via {route.next_hop}, {route.interface}"
        else:
            code = "S" if route.network.prefixlen else "S*"
            way = f"[{route.distance}/0] via {route.next_hop}"
        if route.network.prefixlen == 0:
            default = default or str(route.next_hop)
        table.setdefault(route.network, (code, []))[1].append(way)

    groups: dict[IPv4Network, list[IPv4Network]] = {}
    for network in sorted(table):
        groups.setdefault(_major_network(network), []).append(network)
    lines = [
        "Codes: L - local, C - connected, S - static, * - candidate default",
        *(["       O - OSPF, IA - OSPF inter area, E2 - OSPF external type 2"]
          if learned else []),
        "",
        f"Gateway of last resort is {default} to network 0.0.0.0"
        if default
        else "Gateway of last resort is not set",
        "",
    ]
    for major, networks in groups.items():
        indent = 6
        if networks != [major]:
            indent = 9
            masks = {network.prefixlen for network in networks}
            if len(masks) == 1:
                head = f"{major.network_address}/{masks.pop()} is subnetted, "
                head += f"{len(networks)} subnets"
            else:
                head = f"{major} is variably subnetted, {len(networks)} subnets, "
                head += f"{len(masks)} masks"
            lines.append(" " * 6 + head)
        for network in networks:
            code, ways = table[network]
            start = f"{code:<{indent}}{network} "
            lines.append(start + ways[0])
            lines.extend(" " * len(start) + way for way in ways[1:])
    return "\n".join(lines)


def show_access_lists(router: Router | Switch, only: str | None = None) -> str:
    """Render ``show access-lists [name]``.

    Match counters are left out because traffic is not simulated.
    """
    from netlab.ios.acl import entry_text

    lines: list[str] = []
    for access_list in router.access_lists.values():
        if only not in (None, access_list.name):
            continue
        lines.append(f"{access_list.kind.capitalize()} IP access list {access_list.name}")
        lines.extend(
            f"    {entry.sequence} {entry_text(entry, access_list.kind, listing=True)}"
            for entry in access_list.entries
            if entry.action != "remark"
        )
    return "\n".join(lines)


def show_running_config(state: NetworkState, device: Device) -> str:
    """Render ``show running-config`` from the live state."""
    lines = ["Building configuration...", "", "Current configuration:", "!"]
    lines.extend(_config_lines(device, state))
    lines.append("!end")
    return "\n".join(lines)


def show_startup_config(state: NetworkState, device: Device) -> str:
    """Render ``show startup-config`` from the saved snapshot, if any.

    The snapshot is a frozen serialization of past state; the device is
    reconstructed from it and rendered with the same renderer as the running
    config, so startup output is never synthesized independently.
    """
    if device.startup_config is None:
        return "startup-config is not present"
    restored = _device_from_snapshot(device.startup_config.snapshot)
    if restored is None:
        return "startup-config is not present"
    lines = ["Using saved configuration:", "!"]
    lines.extend(_config_lines(restored))
    lines.append("!end")
    return "\n".join(lines)


__all__ = [
    "_config_lines",
    "show_access_lists",
    "show_interfaces",
    "show_ip_interface_brief",
    "show_ip_route",
    "show_running_config",
    "show_startup_config",
]
