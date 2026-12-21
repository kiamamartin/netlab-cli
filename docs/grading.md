# Grading

Grading is plain, repeatable code: the same lab and the same network always give the same score.
It reads the network state, never the commands you typed, so any configuration that does the job
counts.

```text
lab requirements → one check each → points → Assessment → report
```

## Points

The lab's author gives every requirement its points, and they add up to the lab's total. Each check
returns full, part or no credit, and points are rounded down to a whole number.

A check earns **half** when:

| Situation | Checks |
|---|---|
| The setting is right but its interface is down | addresses, access VLAN, port mode |
| The access VLAN is right but the port is not in access mode | `access_vlan` |
| The port should be a trunk and is an access port | `interface_mode` |
| The trunk works but its allowed VLANs were never limited | `trunk_allowed_vlans` |
| The address is in the right subnet but is not the right one | `ip_address` |
| The route is configured but not in use, or a backup route is always in use | `static_route` |
| A bundle lacks a port or uses another protocol | `etherchannel` |
| Port security is on, but with another setting, or it took the port down | `port_security` |
| Some of the hardening settings asked for are there | `device_hardening` |
| One of the global and link-local IPv6 addresses is right, or the interface is down | `ipv6_address` |
| The IPv6 route is configured but cannot be used | `ipv6_route` |
| The HSRP settings are right but the router has another role, or the other way round | `hsrp` |
| Snooping is on for the VLANs but a port is trusted wrongly, or the other way round | `dhcp_snooping` |
| ARP inspection is on for the VLANs but a port is trusted wrongly, or the other way round | `arp_inspection` |
| Only one of PortFast and BPDU guard is on | `stp_edge` |
| The NTP server is configured but the device is not synchronized through it | `ntp` |
| The syslog host is configured but the level is wrong or the logs do not arrive | `syslog` |
| The SNMP community is there but its access, access list or an old community is wrong | `snmp` |
| The address is translated, but to another one than asked for | `nat_source` |
| The network is learned, but not only by the path asked for, or from the wrong kind of area | `ospf_route` |
| Some of the interfaces are in the area asked for | `ospf_area` |
| The lease has a wrong address, gateway or DNS server | `dhcp_client` |
| Only part of the traffic is treated as the policy says | `access_policy` |

`connectivity` is all or nothing.

Defaults earn nothing, even where they match what is asked: an untouched port is no progress. A lab
that arrives partly configured does start with the points its configuration already earns.

## Expected, found and hint

Every result records what was expected and what was found, and the report shows both for each lost
point. `--hints` adds the cause or the command that fixes it. `expected` and `found` must not contain
commands, because students see them without asking for help.

## Modules

| Module | Responsibility |
|---|---|
| `netlab.grading.engine` | `grade(scenario, state)`: runs the checks in lab order |
| `netlab.grading.registry` | Requirement type → check. An unknown type raises `GradingError` |
| `netlab.grading.checks` | One function per requirement type, returning a `CheckOutcome` |
| `netlab.grading.scoring` | Points, status and totals per category |
| `netlab.grading.models` | `Assessment` and its parts, all frozen |
| `netlab.grading.reports` | The plain-text report. `netlab.cli.panels` draws the framed one |

`grade()` never changes the state, and equal states give equal assessments.

## Adding a requirement type

1. Add the model to `netlab/scenarios/schema.py` and to the `Requirement` union.
2. Write the check in `checks.py` and register it in `registry.py`.
3. If it needs a certain kind of device, add it to `_REQUIRED_DEVICE` in `scenarios/loader.py`.
4. Give it a topic in `netlab/telemetry/__init__.py` for `netlab progress`.
5. Test full, part and no credit, and describe it in [Scenario authoring](scenario-authoring.md).

## What every lab has to prove

Tests in `tests/scenarios/` play each lab through the real command line:

- a known good configuration scores 100;
- an untouched lab scores only what it should;
- each typical mistake loses the points it should, and no others.
