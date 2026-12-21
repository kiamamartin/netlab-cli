# Scenario authoring

A lab is one YAML file. Put it in a `scenarios/` folder and NetLab finds it, or point to a folder
with `--scenarios-dir`. [`ccna-vlan-001.yaml`](../scenarios/vlan/ccna-vlan-001.yaml) is a good one to
copy from.

```bash
netlab list --scenarios-dir my-labs         # reports mistakes in your files
netlab start my-lab --scenarios-dir my-labs
```

## Principles

- **Data, not code.** Everything a lab needs, grading included, is in its file.
- **Objectives describe outcomes** ("Put PC-A in VLAN 10"), never the commands to type.
- **Mistakes are refused when the file loads**, with a message that names the problem.

## File shape

```yaml
id: ccna-vlan-001              # lowercase kebab-case
title: Department VLAN Deployment
version: 1
difficulty: beginner           # beginner|intermediate|advanced|exam|troubleshooting

metadata:
  estimated_minutes: 20
  skills: [vlan, access-ports, trunking]   # tags from the list below

topology:
  devices:
    - name: R1
      type: router             # router|switch|pc|server
      interfaces:
        - name: GigabitEthernet0/0/0   # long or short form; canonicalized on load
    - name: SW1
      type: switch
      interfaces:
        - name: GigabitEthernet0/1
          description: Uplink-to-R1
    - name: PC-A
      type: pc
      interfaces:
        - name: Ethernet0

  links:
    - source: R1:Gi0/0/0       # plain "HOSTNAME:Interface" strings (either end may be abbreviated)
      destination: SW1:Gi0/1

initial_state:                 # optional pre-configuration (troubleshooting labs)
  vlans:
    - { device: SW1, vlan_id: 10, name: ADMIN }
  interfaces:
    - device: SW1
      interface: Gi0/2
      shutdown: true
      switchport: { mode: access, access_vlan: 10 }
      ip: { address: 192.168.10.5, prefix: 24 }
    - device: R1
      interface: Gi0/0/0.10      # subinterfaces are created here, with their 802.1Q tag
      encapsulation: 10
      ip: { address: 192.168.10.1, prefix: 24 }
  hosts:
    - { device: PC-A, gateway: 192.168.10.1 }
  routes:                        # static routes on routers; `distance` is optional
    - { device: R1, network: 192.168.20.0/24, next_hop: 10.0.0.2 }
  configuration:                 # anything else, as IOS lines; on a PC or server, its own commands
    - device: R1
      commands: |
        ip dhcp pool STAFF
         network 192.168.10.0 255.255.255.0
         default-router 192.168.10.1

objectives:
  - Create VLAN 10 for the Administration department.

requirements:                  # deterministic grading rules; points MUST sum to grading.total
  - id: vlan10-exists          # unique within the scenario
    category: VLAN Configuration
    description: VLAN 10 must exist on SW1
    points: 10
    type: vlan_exists
    device: SW1
    vlan_id: 10

verification: []               # reserved, not graded; use a `connectivity` requirement
grading:
  total: 100
```

`configuration` runs last, as if typed in global configuration. Every line has to be accepted
without output, so a typo is reported instead of becoming a hidden fault. On a PC or server the
lines are its own commands, such as `ip address dhcp`, and only output that starts with `%`
counts as an error.

Skill tags: `vlan`, `access-ports`, `trunking`, `native-vlan`, `router-on-a-stick`,
`ipv4-addressing`, `subnetting`, `static-routing`, `access-lists`, `dhcp`, `ospf`,
`spanning-tree`, `etherchannel`, `port-security`, `nat`, `default-gateway`, `management`, `ssh`,
`ipv6`, `hsrp`, `dhcp-snooping`, `arp-inspection`, `cdp-lldp`, `ntp-syslog-snmp` and
`troubleshooting`.

Keep a lab to six devices: its map then fits in an 80-column terminal. Larger labs work, but
`netlab list --diagram` says they are too wide to draw.

## Requirement types

[Grading](grading.md) explains when a check earns half.

| Type | Fields | Checks at grading time |
|---|---|---|
| `vlan_exists` | `device`, `vlan_id`, optional `name` | VLAN exists (and name matches if given) |
| `vlan_name` | `device`, `vlan_id`, `name` | VLAN name equals `name` |
| `interface_mode` | `device`, `interface`, `mode: access\|trunk` | Switchport mode |
| `access_vlan` | `device`, `interface`, `vlan_id` | Access VLAN assignment |
| `trunk_native_vlan` | `device`, `interface`, `vlan_id` | Native VLAN on a trunk |
| `trunk_allowed_vlans` | `device`, `interface`, `vlans` (list) | Allowed VLAN set contains exactly these |
| `ip_address` | `device`, `interface`, `address`, `prefix` | Interface IPv4 address/prefix |
| `host_ip` | `device`, `interface`, `address`, `prefix` | End-host interface IPv4 |
| `host_gateway` | `device`, `gateway` | End-host default gateway |
| `subinterface_encapsulation` | `device`, `interface`, `vlan_id` | 802.1Q tag on a router subinterface |
| `static_route` | `device`, `network` (`192.168.20.0/24`), `next_hop`, optional `without` | Route is in the router's routing table; half the points if it is configured but not in use. With `without` (`R1:Gi0/0/0`), a backup route: in use only when the cable there is gone; half if it is always in use |
| `access_policy` | `source`, `destination` (a PC or server), `deny`, optional `allow`; lists of `icmp`, `tcp/<port>`, `udp/<port>` | An access list stops everything in `deny` and nothing in `allow`; half if only partly. Traffic that fails for another reason does not count as stopped |
| `nat_source` | `source`, `destination`, `first_address`, optional `last_address` | `destination` sees `source` with an address in this range; half if it is translated to another one |
| `nat_published` | `source`, `destination`, `address` | `source` gets an answer from `destination` at this translated address |
| `ospf_neighbor` | `device`, `neighbor` (routers) | The two are OSPF neighbours |
| `ospf_route` | `device`, `network`, optional `next_hop` and `inter_area` | Router learned the network by OSPF, and only by way of `next_hop` if given; with `inter_area`, from another area (`true`, O IA) or its own (`false`); half if by another path or the other kind |
| `ospf_area` | `device` (a router), `areas` (interface: area) | These interfaces take part in OSPF in these areas; half if some do |
| `ospf_passive` | `device`, `interface` | Interface takes part in OSPF and is passive |
| `stp_root` | `device` (a switch), `vlan_id` | Switch is the spanning-tree root of the VLAN because of its priority. Being the root by address alone earns nothing |
| `stp_edge` | `device` (a switch), `interface` | Port has PortFast and BPDU guard; half with one of them |
| `etherchannel` | `device` (a switch), `interfaces` (list), optional `protocol: lacp\|pagp\|static` | These ports are bundled into one link, by this protocol; half if a port is left out or the protocol differs |
| `port_security` | `device` (a switch), `interface`, optional `maximum`, `violation: protect\|restrict\|shutdown`, `sticky: true\|false` and `host` (a PC or server) | Port security is on with these settings, and the port is up; half if one is wrong. With `host`, its address is the only one typed in |
| `remote_access` | `source`, `destination` (a router or switch), `address`, `protocol: ssh\|telnet`, optional `allowed` (default `true`) and `username` | `source` signs in to `destination` at `address`. With `allowed: false`, the vty lines refuse the protocol, by `transport input` or `access-class`, while the address still answers, so cutting the device off earns nothing |
| `device_hardening` | `device` (a router or switch), optional `enable_secret`, `password_encryption`, `console_login` (each `true`) and `ssh_version: 2` | The settings asked for are there; half if only some are |
| `ipv6_address` | `device` (a router or host), `interface`, `address` (`2001:db8::1/64`) and/or `link_local` | Interface has these addresses and is up; half if only one is right, or it is down |
| `ipv6_route` | `device` (a router), `network`, optional `interface` and `next_hop` | A static IPv6 route like this is in use; half if configured but not usable |
| `ipv6_autoconfig` | `device` (a PC or server), `network` | Host made itself an address in this /64 by SLAAC |
| `ntp` | `device` (a router or switch), `server` (an address) | The device takes its time from this server, and is synchronized through it; half if it is configured but not synchronized |
| `syslog` | `device` (a router or switch), `host` (an address), `level` (such as `warnings`) | Logs of this level go to the host, and arrive; half if the host is configured but the level is wrong or the logs do not arrive |
| `snmp` | `device` (a router or switch), `community`, optional `access` (`ro` or `rw`), `allowed`, `denied` (PCs and servers) and `removed` (communities) | The community is there with this access; the `allowed` managers can read with it, the `denied` cannot, and the `removed` communities are gone; half if the community is there but something else is wrong |
| `discovery` | `device` (a router or switch), `protocol` (`cdp` or `lldp`), `sees` and `hidden_from` (lists of routers and switches; at least one) | The device lists every neighbor in `sees`, and no device in `hidden_from` lists it; all or nothing |
| `arp_inspection` | `device` (a switch), `vlans` (list), `trusted` and `untrusted` (lists of ports) | ARP inspection is on for these VLANs, and these ports are trusted or not; half if only the VLANs or only the ports are right |
| `dhcp_snooping` | `device` (a switch), `vlans` (list), `trusted` and `untrusted` (lists of ports) | Snooping is on for these VLANs, and these ports are trusted or not; half if only the switch settings or only the ports are right |
| `hsrp` | `device` (a router), `interface`, `group`, `virtual_ip`, optional `priority`, `preempt` and `state: active\|standby` | The standby group has these settings and the router has this role; half if only the settings or only the role are right |
| `dhcp_client` | `device`, `first_address`, `last_address`, `gateway`, optional `dns_server` and `server` (the router the lease must come from) | Host has an address from DHCP in this range with these settings; half if a setting is wrong |
| `connectivity` | `source`, `destination` (a PC or server), optional `without` and `ipv6: true` | `source` gets a ping reply from `destination`; with `without` (`R1:Gi0/0/0`), also when the cable there is pulled out |

`connectivity` grades the outcome, whatever addresses or VLANs the student chose, and is all or
nothing. Pair it with specific requirements so that a nearly finished lab still earns points:

```yaml
  - id: pc-a-reaches-pc-b
    category: Connectivity
    description: PC-A must reach PC-B
    points: 10
    type: connectivity
    source: PC-A
    destination: PC-B
```

## Validation rules

- `id` matches `^[a-z0-9]+(-[a-z0-9]+)*$`; `title` non-empty; `version >= 1`.
- `difficulty` is one of the five levels.
- Device hostnames are unique; subinterface `parent` must be declared in the same device.
- Link endpoints must be `HOSTNAME:Interface` strings naming existing interfaces (built and checked
  against real devices at load time — duplicate endpoints, unknown devices/interfaces fail here).
- Requirement `id`s are unique; `points > 0`; requirement points **must sum to `grading.total`**.
- Every field list is closed: unknown keys anywhere in the file are rejected.
- Each requirement names a device of the right kind (`vlan_exists` needs a switch, `host_gateway` a
  PC or server) and an existing port. Subinterfaces need an existing parent; `Loopback` and `Vlan`
  interfaces may be left for the student to create.
- Both ends of a `verification` check exist, and `initial_state` applies cleanly.

A file that fails any of this is refused when it loads: `netlab list` reports it and it cannot be
started.

## Troubleshooting labs

Put a finished network in `initial_state` with the faults built in, and set
`difficulty: troubleshooting`.

- **Grade symptoms, not settings.** The report shows what was expected and found for every lost
  point, so a check on the broken setting gives the answer away. `connectivity` checks only say
  "no reply"; `--hints` names the cause.
- **Let each fault earn points alone**, so students can repair them in any order. If one fault hides
  another, say in the objectives that it can happen.
- **Add a few low-value checks that already pass**, so working around the design costs something.

See `scenarios/troubleshooting/` for examples.

## Changing a published lab

Raise `version` whenever requirements, points or the topology change. Sessions remember the version
they were started on, and `resume`, `assess` and `status` tell the student when it differs.

## Loading scenarios programmatically

```python
from netlab.scenarios import build_initial_state, load_scenario_file

scenario = load_scenario_file("scenarios/vlan/ccna-vlan-001.yaml")
state = build_initial_state(scenario)   # NetworkState ready for a lab session
```

`discover_scenarios(directory)` returns `(loaded, errors)` so one broken file cannot hide the rest
of the library; `netlab list` uses this.
