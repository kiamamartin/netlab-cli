# NetLab CLI

[![CI](https://github.com/kiamamartin/netlab-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/kiamamartin/netlab-cli/actions/workflows/ci.yml)

Practise CCNA networking in your terminal. NetLab gives you a small simulated network, an
IOS-style command line on every router, switch and PC, and a score that tells you exactly what is
right, what is wrong and why.

No images to download, no virtual machines and no account: everything runs on your computer.

![The full-screen app with the network, the objectives and a switch console](docs/images/fullscreen.svg)

## Features

- **An IOS-style console.** Abbreviations (`conf t`), modes, `?`, `do`, `no` and the familiar
  `% Invalid input detected at '^' marker.` You can paste a configuration as it is.
- **A network that behaves.** `ping` and `telnet` follow your VLANs, trunks, subinterfaces, routes
  and access lists, there and back. `show` output always comes from the live state.
- **Honest grading.** The same configuration always earns the same score, half-right work earns
  part of the points, and `--hints` names the cause of each lost point.
- **Troubleshooting labs.** Networks that arrive broken, with trouble tickets to solve.
- **Nothing gets lost.** Every command is saved. Quit at any time and resume later.
- **Progress over time.** First, best and last score per lab, and your weakest topics.
- **30 labs** across the CCNA topics, from VLANs to OSPF areas, DHCP snooping and SNMP.

## Install

You need [Python 3.12 or newer](https://www.python.org/) and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kiamamartin/netlab-cli.git
cd netlab-cli
uv tool install .
netlab list
```

`netlab` now works from any folder, and the labs come with it. To run it from the clone without
installing, use `uv sync` once and then `uv run netlab ...`.

## Your first lab

```bash
netlab tui                                # choose a lab on the start screen, pictured below
netlab tui ccna-vlan-001                  # or open one directly, as pictured above
netlab start ccna-vlan-001 --device SW1   # or as a plain console
```

![The start screen with the logo, the labs with their scores, and details of one lab](docs/images/start.svg)

All of them open the same lab and share its saved progress. The objectives say what the network should
do; how you get there is up to you. A first step on the switch:

```text
SW1> enable
SW1# configure terminal
SW1(config)# vlan 10
SW1(config-vlan)# name ADMIN
SW1(config-vlan)# interface gi0/2
SW1(config-if)# switchport mode access
SW1(config-if)# switchport access vlan 10
SW1(config-if)# do show vlan brief
VLAN Name                             Status    Ports
---- -------------------------------- --------- -------------------------------
1    default                          active    Gi0/1, Gi0/3
10   ADMIN                            active    Gi0/2
```

Move to another device with `connect R1`, and test with `ping`. When you want to know how you are
doing, return to privileged EXEC with `end` and type `submit`, or `submit --hints` for help.
A shortened report:

```text
Score: 20 / 100    (20%)

PASSED
✓ VLAN 10 must exist on SW1                            10/10
✓ VLAN 10 must be named ADMIN                            5/5
✓ SW1 Gi0/2 must be an access port in VLAN 10            5/5

FAILED
✗ SW1 Gi0/1 must operate as an 802.1Q trunk             0/10
    expected: trunk mode
    found:    port mode not set
    hint:     Configure: switchport mode trunk
```

Submit as often as you like. `exit` at the `SW1>` prompt ends the session (`Ctrl-Q` in the
full-screen app), and `netlab resume ccna-vlan-001` continues it.

## Labs

A good order is from top to bottom.

| Lab | Level | Time | What you practise |
|---|---|---|---|
| `ccna-vlan-001` Department VLAN Deployment | beginner | 20 min | VLANs, access ports, a trunk, inter-VLAN routing |
| `ccna-trunk-001` Trunk Configuration and Pruning | beginner | 15 min | Trunks between two switches, allowed VLANs |
| `ccna-mgmt-001` Keys to the Switches | beginner | 20 min | A management VLAN and switch addresses |
| `ccna-cdp-001` Who Is Next Door? | beginner | 20 min | CDP and LLDP neighbors, kept from the ISP |
| `ccna-trunk-002` Inter-VLAN Routing with Router-on-a-Stick | intermediate | 25 min | Subinterfaces, 802.1Q tags, gateways |
| `ccna-stp-001` A Ring Without a Storm | intermediate | 25 min | Spanning tree: root bridges, PortFast, BPDU guard |
| `ccna-bundle-001` Two Cables, One Link | intermediate | 25 min | EtherChannel with LACP and PAgP |
| `ccna-portsec-001` Who Is on That Port? | intermediate | 20 min | Port security: sticky and typed-in addresses, violation modes |
| `ccna-ssh-001` Lock the Switches | intermediate | 25 min | SSH instead of telnet, local users, `access-class`, enable secret and console password |
| `ccna-tshoot-001` Sales Cannot Be Reached | troubleshooting | 10 min | One VLAN fault |
| `ccna-tshoot-002` Three Tickets, One Server | troubleshooting | 25 min | Three faults in a switched network |
| `ccna-subnet-001` One Block, Four Networks | intermediate | 30 min | Subnetting with networks of different sizes |
| `ccna-route-001` Connect Two Offices | intermediate | 20 min | Static routes |
| `ccna-route-002` The Backup Line | intermediate | 20 min | Default routes, and backup routes with a higher distance |
| `ccna-tshoot-003` Lost Between Offices | troubleshooting | 25 min | Three routing faults across three routers |
| `ccna-ipv6-001` IPv6 Between Two Sites | intermediate | 30 min | IPv6 addresses, link-local gateways, static routes and SLAAC |
| `ccna-ospf-001` Let the Routers Talk | intermediate | 25 min | OSPF neighbours, costs and a backup line |
| `ccna-ospf-002` Areas Apart | intermediate | 30 min | OSPF areas joined by two area border routers |
| `ccna-hsrp-001` Two Routers, One Gateway | intermediate | 25 min | HSRP: a virtual gateway, priority, preempt and failover |
| `ccna-acl-001` Guests Keep Out | intermediate | 25 min | Access lists |
| `ccna-dhcp-001` Addresses for Everyone | intermediate | 25 min | DHCP pools and a relay |
| `ccna-snoop-001` Who Hands Out Addresses? | intermediate | 20 min | DHCP snooping against a rogue DHCP server |
| `ccna-dai-001` Who Is the Gateway? | intermediate | 20 min | Dynamic ARP inspection against a host that claims the gateway's address |
| `ccna-nat-001` Out on the Internet | intermediate | 25 min | Static NAT, a pool and one shared address |
| `ccna-mon-001` Eyes on the Network | intermediate | 25 min | NTP, syslog and SNMP toward one server |
| `ccna-tshoot-004` Monday Morning | troubleshooting | 30 min | Four DHCP and access list faults |
| `ccna-tshoot-005` The New Branch | troubleshooting | 35 min | Four OSPF and NAT faults |
| `ccna-tshoot-006` After the Weekend | troubleshooting | 30 min | Four faults in spanning tree, EtherChannel and port security |
| `ccna-exam-001` Build the Company Network | exam | 60 min | VLANs, static routes, DHCP and access lists, from scratch |
| `ccna-exam-002` Two Sites, One Network | exam | 60 min | EtherChannel, spanning tree, port security, OSPF and NAT |

You can also [write your own](docs/scenario-authoring.md): a lab is one YAML file.

## Commands

| Command | What it does |
|---|---|
| `netlab list` | Show the labs and your scores; `--difficulty` filters |
| `netlab tui [<lab>]` | Choose a lab on the start screen, or open or continue one full screen |
| `netlab start <lab>` | Start a lab as a plain console; `--fresh` discards saved progress |
| `netlab resume <lab>` | Continue where you left off |
| `netlab status [<lab>]` | Show saved sessions and what they score now |
| `netlab assess <lab>` | Grade a saved session; `--hints` adds the fixes |
| `netlab progress [<lab>]` | Show your scores over time and topics to review |
| `netlab reset <lab>` | Back to the start; `--hard` deletes the session |

`netlab <command> --help` lists the options. The [command reference](docs/command-reference.md)
has every device command.

Sessions and scores are kept in `~/.local/share/netlab/sessions/` on your computer. Set
`NETLAB_SESSIONS_DIR` to use another folder.

## What is simulated

| Area | Supported |
|---|---|
| Switching | VLANs, access ports, 802.1Q trunks with native and allowed VLANs, spanning tree, EtherChannel, switch management addresses and default gateways |
| Routing | Connected, static, default and backup routes; OSPF with areas and area border routers; router-on-a-stick; HSRP; IPv6 addresses, EUI-64, link-local, static routes and SLAAC |
| Security | Standard and extended access lists, numbered and named; port security; DHCP snooping; dynamic ARP inspection; SSH, local users, enable secret, console and vty passwords, `access-class` |
| Services | DHCP server, relay and clients; static NAT, pools and PAT; CDP and LLDP; NTP, syslog and SNMP |
| Testing | `ping`, `telnet` to a port, `show` commands and the MAC address table |

Not simulated yet: OSPF stub areas and virtual links, other routing protocols, OSPFv3, DHCPv6,
IPv6 access lists, ARP tables, ARP inspection by access list, SNMPv3, log messages and traffic
counters. NetLab teaches how configuration changes behaviour; it does not copy every detail of IOS.

## How it works

```text
your commands → parser → network state ─┬→ show, ping, telnet
                                        └→ grader → score and reasons
```

One network state is the only source of truth. Commands change it, `show` renders it and the grader
reads it, so the three cannot disagree. Grading is plain, repeatable code without any AI. An
optional instructor (`F8` in `netlab tui`) explains a result afterwards, with a model that runs
locally under Ollama; it never grades or changes the network.
[Architecture](docs/architecture.md) has the details.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
```

Every push runs the same checks on Python 3.12 and 3.14. Start with the
[development guide](docs/development.md).

## Documentation

| Guide | For |
|---|---|
| [Command reference](docs/command-reference.md) | Everything you can type |
| [Scenario authoring](docs/scenario-authoring.md) | Writing labs |
| [Grading](docs/grading.md) | How points are earned |
| [Architecture](docs/architecture.md) | How the code fits together |
| [Development guide](docs/development.md) | Working on NetLab |
| [Changelog](CHANGELOG.md) | What changed in each version |

Early design documents are kept in [docs/history](docs/history/README.md).

## Roadmap

- More labs.
- Running labs on Cisco Modeling Labs or real devices.

## License

[MIT](LICENSE)
