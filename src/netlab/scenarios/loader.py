"""Scenario loading: YAML → validated :class:`Scenario` → initial :class:`NetworkState`.

All failures are raised as :class:`ScenarioError` with file context so invalid
scenarios fail early with useful diagnostics (brief §13).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from netlab.core.enums import ConfigMode, DeviceType, SwitchportMode
from netlab.core.errors import ScenarioError
from netlab.devices.base import Device
from netlab.devices.host import PC, Host, Server
from netlab.devices.interface import (
    Interface,
    canonical_interface_name,
    parse_vlan_list,
)
from netlab.devices.router import Router, StaticRoute
from netlab.devices.switch import Switch
from netlab.network.link import Endpoint, Link
from netlab.network.state import NetworkState
from netlab.network.topology import Topology
from netlab.scenarios.schema import (
    AccessPolicyRequirement,
    ArpInspectionRequirement,
    ConnectivityRequirement,
    DeviceSpec,
    DhcpClientRequirement,
    DhcpSnoopingRequirement,
    DiscoveryRequirement,
    EtherChannelRequirement,
    InitialConfigurationSpec,
    InitialInterfaceSpec,
    NatPublishedRequirement,
    NatSourceRequirement,
    OspfAreaRequirement,
    OspfNeighborRequirement,
    PortSecurityRequirement,
    RemoteAccessRequirement,
    Scenario,
    SnmpRequirement,
    TopologySpec,
)

_YAML_SUFFIXES = (".yaml", ".yml")

# The build copies the repository's scenarios/ here (see pyproject.toml). A
# development install has no copy and reads the repository folder instead.
PACKAGED_SCENARIOS_DIR = Path(__file__).parent / "library"
_CHECKOUT_SCENARIOS_DIR = Path(__file__).parents[3] / "scenarios"


def default_scenarios_dir() -> Path:
    """Where labs come from when no directory is given.

    A ``scenarios`` folder in the current directory wins, so a repository or
    an author's own collection is used in place; otherwise the bundled labs.
    """
    local = Path("scenarios")
    for directory in (local, PACKAGED_SCENARIOS_DIR, _CHECKOUT_SCENARIOS_DIR):
        if directory.is_dir():
            return directory
    return local


def _scenario_error(path: Path | None, message: str) -> ScenarioError:
    prefix = f"{path}: " if path is not None else ""
    return ScenarioError(f"{prefix}{message}")


def _format_validation_error(exc: ValidationError, indent: str = "  ") -> str:
    lines = []
    for error in exc.errors()[:10]:
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"{indent}{location}: {error['msg']}")
    remaining = len(exc.errors()) - 10
    if remaining > 0:
        lines.append(f"{indent}... and {remaining} more error(s)")
    return "\n".join(lines)


def parse_scenario(data: Any, path: Path | None = None) -> Scenario:
    """Validate raw scenario data against the schema."""
    if not isinstance(data, dict):
        raise _scenario_error(path, "scenario must be a YAML mapping at the top level")
    try:
        return Scenario.model_validate(data)
    except ValidationError as exc:
        raise _scenario_error(
            path, f"scenario validation failed:\n{_format_validation_error(exc)}"
        ) from exc


def load_scenario_file(path: str | Path) -> Scenario:
    """Load a scenario YAML file, refusing one that could not be played.

    Beyond the schema this checks that every reference resolves and that the
    starting network can be built, so a mistake surfaces here rather than when
    a student submits.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise _scenario_error(file_path, "scenario file not found")
    try:
        data = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise _scenario_error(file_path, f"invalid YAML: {exc}") from exc
    scenario = parse_scenario(data, file_path)
    problems = validate_requirements(scenario)
    if problems:
        raise _scenario_error(
            file_path,
            "scenario validation failed:\n" + "\n".join(f"  {p}" for p in problems),
        )
    try:
        build_initial_state(scenario)
    except ScenarioError as exc:
        raise _scenario_error(file_path, str(exc)) from exc
    return scenario


def discover_scenarios(
    directory: str | Path,
) -> tuple[list[tuple[Path, Scenario]], list[tuple[Path, str]]]:
    """Discover scenario files under ``directory``.

    Returns successfully loaded scenarios and per-file error messages for
    invalid ones, so a single broken file cannot hide the rest of the library.
    """
    root = Path(directory)
    loaded: list[tuple[Path, Scenario]] = []
    errors: list[tuple[Path, str]] = []
    if not root.is_dir():
        return loaded, errors
    for file_path in sorted(
        child for child in root.rglob("*") if child.suffix in _YAML_SUFFIXES
    ):
        try:
            loaded.append((file_path, load_scenario_file(file_path)))
        except ScenarioError as exc:
            errors.append((file_path, str(exc)))
    return loaded, errors


# --- Initial state builder ------------------------------------------------------


def _instantiate_device(spec: DeviceSpec) -> Device:
    constructors: dict[DeviceType, type[Device]] = {
        DeviceType.ROUTER: Router,
        DeviceType.SWITCH: Switch,
        DeviceType.PC: PC,
        DeviceType.SERVER: Server,
    }
    device = constructors[spec.type](hostname=spec.name)
    for interface_spec in spec.interfaces:
        device.add_interface(
            Interface(
                name=interface_spec.name,
                parent=interface_spec.parent,
                encapsulation_vlan=interface_spec.encapsulation_vlan,
                description=interface_spec.description,
            )
        )
    return device


def _endpoint_of(ref: str) -> Endpoint:
    hostname, _, interface = ref.rpartition(":")
    return Endpoint(device=hostname, interface=canonical_interface_name(interface))


def _build_topology(spec: TopologySpec) -> Topology:
    devices: dict[str, Device] = {}
    for device_spec in spec.devices:
        devices[device_spec.name] = _instantiate_device(device_spec)
    links = [
        Link(source=_endpoint_of(link_spec.source.ref),
             destination=_endpoint_of(link_spec.destination.ref))
        for link_spec in spec.links
    ]
    try:
        return Topology(devices=devices, links=links)
    except Exception as exc:
        raise _scenario_error(None, str(exc)) from exc


def _apply_initial_interfaces(state: NetworkState, specs: list[InitialInterfaceSpec]) -> None:
    for spec in specs:
        try:
            device = state.device(spec.device)
            if "." in spec.interface and spec.interface not in device.interfaces:
                # Routers start without subinterfaces, so configuring one creates it.
                if not isinstance(device, Router):
                    raise TypeError(f"{spec.device} is not a router")
                parent = device.get_interface(spec.interface.rsplit(".", 1)[0])
                device.add_interface(Interface(name=spec.interface, parent=parent.name))
            interface = device.get_interface(spec.interface)
            if spec.encapsulation is not None:
                if not interface.is_subinterface:
                    raise ValueError("encapsulation is only valid on subinterfaces")
                interface.encapsulation_vlan = spec.encapsulation
            if spec.description is not None:
                interface.description = spec.description
            if spec.shutdown is not None:
                interface.admin_enabled = not spec.shutdown
            if spec.switchport is not None:
                if spec.switchport.mode is not None:
                    interface.switchport_mode = SwitchportMode(spec.switchport.mode)
                if spec.switchport.access_vlan is not None:
                    interface.access_vlan = spec.switchport.access_vlan
                if spec.switchport.native_vlan is not None:
                    interface.native_vlan = spec.switchport.native_vlan
                if spec.switchport.allowed is not None:
                    interface.allowed_vlans = (
                        set(parse_vlan_list(spec.switchport.allowed))
                        if spec.switchport.allowed
                        else set()
                    )
            if spec.ip is not None:
                interface.set_ip(spec.ip.address, spec.ip.prefix)
        except Exception as exc:
            raise _scenario_error(
                None, f"initial_state: {spec.device}:{spec.interface}: {exc}"
            ) from exc


def _apply_configuration(state: NetworkState, spec: InitialConfigurationSpec) -> None:
    """Run the lines as if typed in global configuration; all have to be accepted."""
    # Imported here because the CLI engine itself imports the scenario schema.
    from netlab.ios.machine import CliSession

    where = f"initial_state: configuration of {spec.device}"
    try:
        device = state.device(spec.device)
    except Exception as exc:
        raise _scenario_error(None, f"{where}: {exc}") from exc
    session = CliSession(state, spec.device)
    session.execute("enable")
    # A host has no configuration mode: its commands, such as ipv6 address, are typed at once.
    host = isinstance(device, Host)
    if not host:
        session.execute("configure terminal")
    for line in spec.commands.splitlines():
        output = session.execute(line)
        left = session.mode in (ConfigMode.USER_EXEC, ConfigMode.PRIVILEGED_EXEC) and not host
        # A host may answer, as ip address dhcp does with its settings; only errors count.
        failed = output.startswith("%") if host else bool(output)
        if failed or left:
            reason = output.splitlines()[0] if output else "leaves configuration mode"
            raise _scenario_error(None, f"{where}: {line.strip()!r}: {reason}")


def build_initial_state(scenario: Scenario) -> NetworkState:
    """Build the scenario's starting :class:`NetworkState`.

    Instantiates devices from the topology spec, validates links against real
    interfaces, then applies ``initial_state`` (VLANs, interface configuration,
    host gateways, static routes, IOS configuration lines) for troubleshooting-style labs.
    """
    try:
        topology = _build_topology(scenario.topology)
    except ScenarioError:
        raise
    except Exception as exc:
        raise _scenario_error(None, str(exc)) from exc

    state = NetworkState(topology=topology)
    initial = scenario.initial_state

    if initial is not None:
        for vlan_spec in initial.vlans:
            try:
                device = state.device(vlan_spec.device)
                if not isinstance(device, Switch):
                    raise TypeError(f"{vlan_spec.device} is not a switch")
                if vlan_spec.vlan_id in device.vlans:
                    if vlan_spec.name is not None:
                        device.set_vlan_name(vlan_spec.vlan_id, vlan_spec.name)
                else:
                    device.create_vlan(vlan_spec.vlan_id, vlan_spec.name)
            except Exception as exc:
                raise _scenario_error(
                    None,
                    f"initial_state: VLAN {vlan_spec.vlan_id} on {vlan_spec.device}: {exc}",
                ) from exc

        _apply_initial_interfaces(state, initial.interfaces)

        for host_spec in initial.hosts:
            try:
                device = state.device(host_spec.device)
                if not isinstance(device, Host):
                    raise TypeError(f"{host_spec.device} is not an end host")
                device.default_gateway = host_spec.gateway
            except Exception as exc:
                raise _scenario_error(
                    None, f"initial_state: gateway on {host_spec.device}: {exc}"
                ) from exc

        for route_spec in initial.routes:
            try:
                device = state.device(route_spec.device)
                if not isinstance(device, Router):
                    raise TypeError(f"{route_spec.device} is not a router")
                device.add_static_route(
                    StaticRoute(
                        network=route_spec.network,
                        next_hop=route_spec.next_hop,
                        distance=route_spec.distance,
                    )
                )
            except Exception as exc:
                raise _scenario_error(
                    None, f"initial_state: route on {route_spec.device}: {exc}"
                ) from exc

        for configuration in initial.configuration:
            _apply_configuration(state, configuration)

    return state


def resolve_scenario(scenarios_dir: str | Path, scenario_id: str) -> tuple[Path, Scenario]:
    """Locate a scenario by id within ``scenarios_dir`` (doc §55: netlab start)."""
    loaded, errors = discover_scenarios(scenarios_dir)
    for path, scenario in loaded:
        if scenario.id == scenario_id:
            return path, scenario
    available = ", ".join(scenario.id for _p, scenario in loaded) or "none"
    message = (
        f"scenario {scenario_id!r} not found in {scenarios_dir} "
        f"(available: {available})"
    )
    if errors:  # the lab asked for may be one of these
        message += "\nThese files could not be loaded:\n" + "\n".join(
            error for _path, error in errors
        )
    raise ScenarioError(message)


_SWITCH = (DeviceType.SWITCH,)
_HOST = (DeviceType.PC, DeviceType.SERVER)
_REQUIRED_DEVICE: dict[str, tuple[DeviceType, ...]] = {
    "vlan_exists": _SWITCH,
    "vlan_name": _SWITCH,
    "interface_mode": _SWITCH,
    "access_vlan": _SWITCH,
    "trunk_native_vlan": _SWITCH,
    "trunk_allowed_vlans": _SWITCH,
    "host_ip": _HOST,
    "host_gateway": _HOST,
    "dhcp_client": _HOST,
    "subinterface_encapsulation": (DeviceType.ROUTER,),
    "static_route": (DeviceType.ROUTER,),
    "ospf_neighbor": (DeviceType.ROUTER,),
    "ospf_route": (DeviceType.ROUTER,),
    "ospf_passive": (DeviceType.ROUTER,),
    "ospf_area": (DeviceType.ROUTER,),
    "stp_root": _SWITCH,
    "stp_edge": _SWITCH,
    "etherchannel": _SWITCH,
    "port_security": _SWITCH,
    "device_hardening": (DeviceType.ROUTER, DeviceType.SWITCH),
    "ipv6_address": (DeviceType.ROUTER, *_HOST),
    "ipv6_route": (DeviceType.ROUTER,),
    "ipv6_autoconfig": _HOST,
    "hsrp": (DeviceType.ROUTER,),
    "dhcp_snooping": _SWITCH,
    "arp_inspection": _SWITCH,
    "discovery": (DeviceType.ROUTER, DeviceType.SWITCH),
    "ntp": (DeviceType.ROUTER, DeviceType.SWITCH),
    "syslog": (DeviceType.ROUTER, DeviceType.SWITCH),
    "snmp": (DeviceType.ROUTER, DeviceType.SWITCH),
}
_BETWEEN_DEVICES = (
    ConnectivityRequirement,
    AccessPolicyRequirement,
    NatSourceRequirement,
    NatPublishedRequirement,
)
# Interfaces without hardware: the student creates them during the lab.
_VIRTUAL_INTERFACES = ("Loopback", "Vlan", "Port-channel")


def validate_requirements(scenario: Scenario) -> list[str]:
    """Semantic checks beyond the schema; returns human-readable problems.

    Checks that requirement devices/interfaces exist in the topology so
    scenarios cannot ship with ungradeable rules. The grading engine performs
    the actual state comparisons at assessment time.
    """
    problems: list[str] = []
    devices = {spec.name: spec for spec in scenario.topology.devices}
    interface_names: dict[str, set[str]] = {
        name: {iface.name for iface in spec.interfaces} for name, spec in devices.items()
    }

    cabled = {
        (end.device, end.interface)
        for link in scenario.topology.links
        for end in (_endpoint_of(link.source.ref), _endpoint_of(link.destination.ref))
    }

    for requirement in scenario.requirements:
        without = getattr(requirement, "without", None)
        if without is not None:
            end = _endpoint_of(without.ref)
            if (end.device, end.interface) not in cabled:
                problems.append(f"{requirement.id}: there is no cable at {without.ref!r}")
                continue
        if isinstance(requirement, RemoteAccessRequirement):
            ends = (requirement.source, requirement.destination)
            unknown = [name for name in ends if name not in devices]
            problems.extend(f"{requirement.id}: unknown device {name!r}" for name in unknown)
            kind = None if unknown else devices[requirement.destination].type
            if kind is not None and kind not in (DeviceType.ROUTER, DeviceType.SWITCH):
                problems.append(
                    f"{requirement.id}: remote_access needs a router or switch as destination, "
                    f"but {requirement.destination} is a {kind.value}"
                )
            continue
        if isinstance(requirement, _BETWEEN_DEVICES):
            ends = (requirement.source, requirement.destination)
            unknown = [name for name in ends if name not in devices]
            problems.extend(f"{requirement.id}: unknown device {name!r}" for name in unknown)
            if unknown:
                continue
            kind = devices[requirement.destination].type
            if requirement.source == requirement.destination:
                problems.append(
                    f"{requirement.id}: source and destination are both {requirement.source}"
                )
            elif kind not in _HOST:
                problems.append(
                    f"{requirement.id}: {requirement.type} needs a pc or server as destination, "
                    f"but {requirement.destination} is a {kind.value}"
                )
            continue
        device = getattr(requirement, "device", None)
        if device is None:
            continue
        if device not in devices:
            problems.append(f"{requirement.id}: unknown device {device!r}")
            continue
        kind = devices[device].type
        needed = _REQUIRED_DEVICE.get(requirement.type)
        if needed is not None and kind not in needed:
            wanted = " or ".join(option.value for option in needed)
            problems.append(
                f"{requirement.id}: {requirement.type} needs a {wanted}, "
                f"but {device} is a {kind.value}"
            )
            continue
        if isinstance(requirement, OspfNeighborRequirement):
            other = devices.get(requirement.neighbor)
            is_router = other is not None and other.type is DeviceType.ROUTER
            if not is_router or requirement.neighbor == device:
                problems.append(
                    f"{requirement.id}: neighbor must be another router, "
                    f"not {requirement.neighbor!r}"
                )
            continue
        if isinstance(requirement, EtherChannelRequirement):
            problems.extend(
                f"{requirement.id}: {device} has no interface {name!r}"
                for name in requirement.interfaces
                if name not in interface_names[device]
            )
            continue
        if isinstance(requirement, DhcpSnoopingRequirement | ArpInspectionRequirement):
            problems.extend(
                f"{requirement.id}: {device} has no interface {name!r}"
                for name in (*requirement.trusted, *requirement.untrusted)
                if name not in interface_names[device]
                and not name.startswith(_VIRTUAL_INTERFACES)
            )
            continue
        if isinstance(requirement, DiscoveryRequirement):
            problems.extend(
                f"{requirement.id}: {other!r} must be a router or switch of the lab"
                for other in (*requirement.sees, *requirement.hidden_from)
                if other not in devices
                or devices[other].type not in (DeviceType.ROUTER, DeviceType.SWITCH)
            )
        if isinstance(requirement, OspfAreaRequirement):
            problems.extend(
                f"{requirement.id}: {requirement.device} has no interface {name!r}"
                for name in requirement.areas
                if name not in interface_names[requirement.device]
                and not name.startswith(_VIRTUAL_INTERFACES)
            )
        if isinstance(requirement, SnmpRequirement):
            problems.extend(
                f"{requirement.id}: manager {other!r} must be a PC or server of the lab"
                for other in (*requirement.allowed, *requirement.denied)
                if other not in devices or devices[other].type not in _HOST
            )
        server = getattr(requirement, "server", None)
        if isinstance(requirement, DhcpClientRequirement) and server is not None and (
            server not in devices or devices[server].type is not DeviceType.ROUTER
        ):
            problems.append(f"{requirement.id}: server must be a router, not {server!r}")
        if isinstance(requirement, PortSecurityRequirement) and requirement.host is not None:
            other = devices.get(requirement.host)
            if other is None or other.type not in (DeviceType.PC, DeviceType.SERVER):
                problems.append(
                    f"{requirement.id}: host must be a PC or server, not {requirement.host!r}"
                )
        interface = getattr(requirement, "interface", None)
        if interface is None:
            continue
        # Subinterfaces (names containing '.') are created by the student during
        # the lab, so only their declared parent is verified here.
        parent, dot, _number = interface.partition(".")
        if interface.startswith(_VIRTUAL_INTERFACES) or parent in interface_names[device]:
            continue
        problem = f"{requirement.id}: {device} has no interface {parent!r}"
        problems.append(f"{problem} to create {interface!r} on" if dot else problem)

    for check in scenario.verification:
        if check.source not in devices:
            problems.append(
                f"verification {check.id}: unknown source device {check.source!r}"
            )
        if check.destination not in devices:
            problems.append(
                f"verification {check.id}: unknown destination device "
                f"{check.destination!r}"
            )

    return problems


__all__ = [
    "build_initial_state",
    "default_scenarios_dir",
    "discover_scenarios",
    "load_scenario_file",
    "parse_scenario",
    "resolve_scenario",
    "validate_requirements",
]
