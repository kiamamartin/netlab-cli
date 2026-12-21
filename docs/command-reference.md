# Command reference

- [`netlab` commands](#netlab-commands)
- [Full-screen app](#full-screen-app)
- [Console keys and history](#console-keys-and-history)
- [How the command line behaves](#how-the-command-line-behaves)
- [Device commands](#device-commands)
- [PCs and servers](#pcs-and-servers)
- [Limits](#limits)

## `netlab` commands

| Command | Effect |
|---|---|
| `netlab list` | List the labs. Broken lab files are reported and skipped. `--difficulty <level>` filters, `--diagram` / `--no-diagram` shows or hides the drawings |
| `netlab devices --scenario-id <lab>` | Devices, interfaces and topology diagram of a lab |
| `netlab start <lab> [--device <name>]` | Start a lab. Refuses if there is saved progress; `--fresh` discards it |
| `netlab console <lab> [--device <name>]` | The same as `start`, for scripts that use `--scenario` |
| `netlab tui` | Choose a lab on the [start screen](#full-screen-app) |
| `netlab tui <lab> [--device <name>]` | Open a lab [full screen](#full-screen-app), continuing saved progress |
| `netlab resume <lab> [--device <name>]` | Continue on the device you were last using |
| `netlab status [<lab>]` | Saved sessions, or one in detail with its current score |
| `netlab assess <lab> [--hints]` | Grade a saved session |
| `netlab progress [<lab>]` | First, best and last score per lab and your weakest topics; with a lab, each submit and what it lost points on |
| `netlab reset <lab>` | Back to the start of the lab. `--hard` deletes the session, `--all` resets every session |
| `netlab save <lab>` | Create a session without opening it. Never overwrites one |
| `netlab version` | Print the version |

In a terminal at least 80 columns wide, output is framed and coloured. Piped output is plain text,
and `NO_COLOR` is respected.

### Where labs come from

Commands that read labs take `--scenarios-dir`. Without it, NetLab uses a `scenarios/` folder in the
current directory if there is one, otherwise the labs that come with it.

### Saved sessions

Each lab has one session file in `~/.local/share/netlab/sessions/`, or in `NETLAB_SESSIONS_DIR` if
that is set.

- The network is saved after every accepted command and again when you quit. If a save fails,
  NetLab says so.
- A lab that is open in one terminal cannot be opened or reset in another. `status` and `assess`
  still work.
- When a lab has changed since you started it, `resume`, `assess` and `status` tell you.
- `--device` takes the name from the lab, even if you changed the `hostname`.

### Submit history

Every `submit`, `assess`, F5 and F6 is added to `history.sqlite3` in the same folder. Looking at
scores with `list` or `status` does not count. Resetting a lab keeps its history; delete the file to
clear it. Each check in a troubleshooting lab counts towards the topic Troubleshooting.

## Full-screen app

`netlab tui` opens the start screen. Each lab has a light: ○ not started, yellow for started, green
for complete and red for unreadable progress. `↑` and `↓` choose, `Enter` opens the lab or continues
it, and `q` quits. From 116 columns, a panel shows the topics,
devices, network map and objectives of the chosen lab. Leaving a lab leads back to the list, unless it was opened
with `netlab tui <lab>`. `TEXTUAL_ANIMATIONS=none` switches the moving parts off.

A lab shows the objectives, the network and the console together. While the map is hidden or does not fit,
the side panel lists the network instead (● working link, ○ down).
Above the console is a map of the network, which follows every command: green cables are up, red
dashed ones down. A `ping` travels over it, the request in yellow and the reply in blue, and ends in a
✓ or in a ✗ at the last device that had the packet. A smaller one without port names is used where the full one does not fit.

| Key | Effect |
|---|---|
| `F1` | Help |
| `F2` | Switch device |
| `F3` | Show or hide the side panels. They start hidden below 116 columns |
| `F4` | Show the objectives in the console, for when the panel is hidden or too short |
| `F5` / `F6` | Submit / submit with hints. The last score stays on screen |
| `F7` | Show or hide the map. In a window too small for it, opens it on its own screen; `Esc` or `F7` closes that |
| `F8` | After a submit, ask the instructor to explain its result. Needs Ollama, see below |
| `Page Up` / `Page Down` | Scroll the console |
| `Ctrl-Q` | Quit; progress is saved |

### The instructor

`F8` explains the last submit: each lost requirement with what the grader found and how to fix
it, word for word, and one sentence on why it matters. Only that sentence is written by a
language model, one requirement at a time, and it can be wrong. The model gets only the graded
result, never your configuration, and it cannot change the score. It runs on a language model on your own computer under
[Ollama](https://ollama.com), so nothing leaves the machine:

```bash
ollama pull llama3.2        # once
ollama serve                # if Ollama is not running already
```

`NETLAB_INSTRUCTOR_MODEL` picks another model, and `OLLAMA_HOST` another server, as for Ollama
itself. Without Ollama, everything else works as before; `F8` only says how to start it.

## Console keys and history

| Key | Effect |
|---|---|
| `↑` / `↓` | Earlier / later commands. With text typed, only commands that start with it |
| `←` / `→`, `Home` / `End`, `Ctrl-A` / `Ctrl-E` | Move in the line |
| `Backspace`, `Delete` | Delete a character |
| `Ctrl-W` / `Ctrl-U` / `Ctrl-K` | Delete the previous word / the whole line / to the end |
| `Ctrl-C` | Abandon the line; on an empty line, end the session |
| `Ctrl-D` | Delete under the cursor; on an empty line, end the session |

The last 100 accepted commands are remembered until the session ends.

## How the command line behaves

- **Abbreviations.** `conf t` and `configure terminal` are the same. Upper and lower case do not
  matter.
- **Modes.** Commands belong to a mode, as on IOS. Global commands such as `interface`, `vlan` and
  `hostname` also work from a sub-mode, so there is no need to `exit` between blocks.
- **Devices.** Switch commands do not exist on routers, and the other way round.
- **Pasting.** Lines that start with `!` are ignored, so a configuration can be pasted as it is.
- **All or nothing.** A rejected command changes nothing.

| Message | Meaning |
|---|---|
| `% Invalid input detected at '^' marker.` | The word above `^` is wrong here |
| `% Incomplete command.` | Something is missing at the end |
| `% Ambiguous command.` | The abbreviation fits more than one command, like `e` for `enable` and `exit` |

## Device commands

### In every mode

| Command | Effect |
|---|---|
| `connect <device>` | Move to another device; each keeps its own mode. Not an IOS command: it stands for moving the console cable. `connect` alone lists the devices |
| `help` / `?` | List the commands of this mode |
| `exit` | Leave this mode; in user EXEC, end the session |
| `end` | From any configuration mode, back to privileged EXEC |
| `do <command>` | In a configuration mode, run `show`, `ping`, `telnet`, `ssh`, `copy`, `assess` or `submit` |

### EXEC

`show`, `ping`, `telnet` and `ssh` work in user and privileged EXEC; the others need privileged EXEC.

| Command | Devices | Effect |
|---|---|---|
| `enable` / `disable` | all | Enter / leave privileged EXEC |
| `configure terminal` | all | Enter global configuration |
| `show running-config` | all | The current configuration |
| `show startup-config` | all | The configuration saved with `copy` |
| `show interfaces [<interface>]` | all | State, description, address and 802.1Q tag |
| `show ip interface brief` | all | Addresses and state, one line each |
| `show vlan brief` | switches | VLANs and their ports. Trunks are listed under their native VLAN |
| `show mac address-table [vlan <id>\|interface <interface>]` | switches | Which hardware address the switch hears on which port, per VLAN. A port-channel counts as one port, and addresses on a port with port security are `STATIC` |
| `show interfaces trunk` | switches | Trunks, with their native and allowed VLANs |
| `show spanning-tree [vlan <id>]` | switches | Root bridge, and the role, state and cost of each working port, per VLAN. No timers |
| `show etherchannel summary` | switches | Port-channels and their ports: `P` bundled, `I` stand-alone, `s` suspended, `D` down |
| `show port-security` | switches | Ports with port security: addresses allowed and refused, and what happens to the others |
| `show port-security interface <interface>` | switches | The settings of one port, and whether it is up |
| `show port-security address` | switches | Allowed addresses: `SecureConfigured` typed in, `SecureSticky` or `SecureDynamic` learned |
| `show ip ssh` | routers, switches | Whether SSH is on, and its version: 1.99 allows both |
| `show standby [brief]` | routers | HSRP groups: state, virtual address, priority, preempt, and the active and standby routers |
| `show ipv6 interface brief` | routers | Link-local and global IPv6 addresses of each interface, with its state |
| `show ipv6 route` | routers | Connected, local and static IPv6 routes in use |
| `show ip route` | routers | Connected, local, static and OSPF routes in use; `O IA` for those from another area. A route whose next hop cannot be reached is left out |
| `show ip ospf neighbor` | routers | OSPF neighbours and their role on the link. No timers |
| `show ip ospf interface brief` | routers | Interfaces that take part in OSPF, with area, cost and number of neighbours |
| `show ip protocols` | routers | OSPF settings: router ID, whether it is an area border router, its areas, networks and passive interfaces |
| `show access-lists [<name>]` | routers, switches | Access lists with sequence numbers. Also `show ip access-lists` |
| `show ip nat translations` | routers | Static translations, and those that `ping` and `telnet` used |
| `show ip nat statistics` | routers | Inside and outside interfaces, rules and pools. No counters |
| `clear ip nat translation *` | routers | Forget the translations in use; static ones stay |
| `show ntp {status\|associations}` | routers, switches | Whether the clock is synchronized, its stratum and reference; or each NTP server and what it answers |
| `show clock` | routers, switches | The time in the configured time zone, with `*` in front when not synchronized |
| `show logging` | routers, switches | Logging levels, and each syslog server with `link up` or `link down` |
| `show snmp [community\|host]` | routers, switches | The SNMP agent; its communities and access lists; or its notification hosts |
| `show cdp [neighbors [detail]]` | routers, switches | CDP timers; or the neighbors it found on each port, with their address, platform and port |
| `show lldp [neighbors [detail]]` | routers, switches | The same for LLDP |
| `show ip arp inspection [interfaces]` | switches | The inspected VLANs and extra checks; or the trust and rate of each port |
| `show ip dhcp snooping [binding]` | switches | Whether snooping is on, its VLANs and trusted ports; or the leases it saw on untrusted ports |
| `show ip dhcp binding` | routers | Addresses handed out, with the client's name |
| `clear ip dhcp binding *\|<address>` | routers | Forget leases. Clients keep their address until they ask again |
| `ping <address>` | all | Five echos: `!` answered, `.` lost. An IPv6 address works too, also as `ping ipv6 <address>`; a link-local one does not |
| `telnet <address> [<port>]` | all | Test a TCP port (default 23): open, refused or timed out. A router or switch takes telnet only as its vty lines allow |
| `ssh [-v 2] -l <user> <address>` | all | Sign in by SSH: works, refused, authentication failed or timed out. The password is not asked, and no remote session opens: use `connect` |
| `copy running-config startup-config` | all | Save the configuration |
| `submit` / `assess` | all | Grade the lab. `--hints` adds how to fix each lost point |

`ping` has to succeed there and back. When routes share traffic, all of them have to work.

### Global configuration

| Command | Devices | Effect |
|---|---|---|
| `hostname <name>` | all | Rename the device |
| `ntp server <address>` | routers, switches | Take the time from this server. A router or switch serves time once it has it |
| `ntp master [stratum]` | routers, switches | Serve the time from the device's own clock, at stratum 8 unless given |
| `clock timezone <name> <hours> [minutes]` | routers, switches | The local time zone, for `show clock` |
| `logging host <address>` | routers, switches | Send log messages to this syslog server |
| `logging trap <level>` | routers, switches | The least severe level sent to syslog servers, by name or 0 to 7. Informational by default |
| `logging buffered [size] [level]` | routers, switches | Keep messages in memory. Shown and saved |
| `snmp-server community <name> [ro\|rw] [acl]` | routers, switches | Let SNMP managers read, or write, with this string; a standard access list limits who |
| `snmp-server location <text>`, `snmp-server contact <text>` | routers, switches | Shown in `show snmp` |
| `snmp-server host <address> [version 1\|2c] <community>`, `snmp-server enable traps` | routers, switches | Where notifications go. Shown and saved |
| `ip default-gateway <address>` | switches | Where the switch sends its own traffic for other networks, such as NTP and syslog |
| `[no] cdp run` | routers, switches | Turn CDP on or off on the whole device. On by default |
| `cdp timer <5-254>`, `cdp holdtime <10-255>` | routers, switches | How often CDP advertises, and how long a neighbor keeps it. Shown and saved |
| `[no] lldp run` | routers, switches | Turn LLDP on or off on the whole device. Off by default |
| `lldp timer <seconds>`, `lldp holdtime <seconds>` | routers, switches | The same for LLDP |
| `interface <interface>` | all | Configure an interface; `gi0/1` and `gi 0/1` both work. Creates subinterfaces, loopbacks, VLAN interfaces and, on switches, port-channels |
| `interface range <list>` | all | Configure several at once: `gi0/1 - 4`, or a list such as `gi0/1 - 2, gi0/7`. Each command then runs on every one; if it fails on one, none of them change |
| `vlan <id>` | switches | Create or configure a VLAN. `no` deletes it; its ports keep the assignment |
| `spanning-tree vlan <list> priority <n>` | switches | The lowest priority becomes the root; steps of 4096, default 32768 |
| `spanning-tree vlan <list> root primary\|secondary` | switches | Set a priority low enough to win now, or 28672 for the runner-up |
| `spanning-tree mode pvst\|rapid-pvst` | switches | Changes what `show` says; both converge at once here |
| `ip arp inspection vlan <list>` | switches | Inspect ARP in these VLANs: on untrusted ports, only ARP the DHCP snooping bindings back gets through; `no` takes VLANs away |
| `ip arp inspection validate {src-mac\|dst-mac\|ip}...` | switches | Extra checks. Shown and saved; they change nothing here |
| `ip dhcp snooping` | switches | Turn DHCP snooping on. It works only in the VLANs named below |
| `ip dhcp snooping vlan <list>` | switches | The VLANs to snoop; `no` takes VLANs away |
| `no ip dhcp snooping information option` | switches | Stop inserting option 82. Shown and saved, but it changes nothing here |
| `spanning-tree portfast default` | switches | PortFast on every port that is not a trunk |
| `spanning-tree portfast bpduguard default` | switches | BPDU guard on every PortFast port |
| `ip route <network> <mask> <next-hop> [<distance>]` | routers | Add a static route. `0.0.0.0 0.0.0.0` is the default route, and a higher distance makes a backup. `no` removes the routes that match |
| `ipv6 unicast-routing` | routers | Pass IPv6 packets on, and send router advertisements for SLAAC. A router pings without it |
| `ipv6 route <prefix>/<n> [<interface>] [<next-hop>] [<distance>]` | routers | Static IPv6 route: `::/0` is the default route. A link-local next hop needs the interface before it. `no` removes it |
| `ip nat inside source static <inside> <outside>` | routers | Give one host its own outside address, in both directions |
| `ip nat pool <name> <first> <last> netmask <mask>` | routers | Outside addresses to hand out; `prefix-length <n>` works too |
| `ip nat inside source list <acl> pool <name> [overload]` | routers | Translate what the access list permits to the pool. One rule per access list |
| `ip nat inside source list <acl> interface <interface> [overload]` | routers | Translate to the address of this interface, always shared |
| `router ospf <process-id>` | routers | Configure OSPF in its own mode; `no` stops it. One process per router |
| `access-list <number> permit\|deny\|remark ...` | routers, switches | Add to a numbered list: 1-99 and 1300-1999 are standard, 100-199 and 2000-2699 extended. `no access-list <number>` deletes the whole list |
| `ip access-list standard\|extended <name>` | routers, switches | Edit a list in its own mode; `no` deletes it. A switch uses its lists only for `access-class` |
| `ip dhcp excluded-address <first> [<last>]` | routers | Addresses DHCP must not hand out; `no` undoes it |
| `ip dhcp pool <name>` | routers | Configure an address pool; `no` deletes it and its leases |
| `enable secret <password>` | routers, switches | Protect `enable`, stored as a digest. `enable password` stores it as typed |
| `username <name> [privilege <n>] secret\|password <password>` | routers, switches | A user for `login local`; `no username <name>` removes it |
| `service password-encryption` | routers, switches | Show plain passwords in type 7 instead |
| `ip domain-name <name>` | routers, switches | The domain, needed for the keys. Also `ip domain name` |
| `crypto key generate rsa [general-keys] modulus <360-4096>` | routers, switches | Make the RSA keys, which turns SSH on. Needs a hostname of its own and a domain. `crypto key zeroize rsa` removes them |
| `ip ssh version 2` | routers, switches | Allow only version 2; needs keys of 768 bits or more |
| `line console 0`, `line vty 0 4` | routers, switches | Configure the console or the vty lines in their own mode. `line vty 0 15` configures the same lines |

### Interface configuration

| Command | Devices | Effect |
|---|---|---|
| `description <text>` | all | Describe the interface |
| `[no] cdp enable` | routers, switches | CDP on this port, both ways. On by default |
| `[no] lldp transmit`, `[no] lldp receive` | routers, switches | Send, or take in, LLDP on this port. Both on by default |
| `shutdown` / `no shutdown` | all | Turn the interface off / on |
| `ip address <address> <mask>` | all | Set the address; the mask may be `/24`. `no ip address` clears it |
| `ipv6 address <address>/<n>` | routers | A global IPv6 address; may be repeated. `<prefix>/<n> eui-64` makes the host part from the hardware address |
| `ipv6 address <FE80::x> link-local` | routers | Choose the link-local address instead of the one made from the hardware address. `no ipv6 address` removes them all |
| `ipv6 enable` | routers | IPv6 with only a link-local address |
| `standby [<group>] ip <address>` | routers | HSRP: share this gateway address with the other routers in the group on the link. Group 0 if left out |
| `standby [<group>] priority <0-255>` | routers | The highest priority becomes active, then the highest interface address; default 100 |
| `standby [<group>] preempt` | routers | Take over again when coming back with a higher priority. `no standby <group> [<setting>]` removes the group or one setting |
| `encapsulation dot1q <vlan>` | routers | 802.1Q tag of a subinterface |
| `ip nat inside`, `ip nat outside` | routers | Side of this interface for address translation |
| `ip ospf cost <cost>` | routers | Cost of sending from this interface; `no` restores the default |
| `ip access-group <name> in\|out` | routers | Apply an access list; `no` takes it off |
| `ip helper-address <address>` | routers | Pass DHCP requests on to this server; may be repeated. `no` removes one, or all |
| `switchport mode access\|trunk` | switches | Port mode |
| `switchport access vlan <id>` | switches | Access VLAN, created if needed. Does not set the mode |
| `switchport trunk allowed vlan <list>` | switches | Allowed VLANs. Also `all`, `add`, `remove` and `except` |
| `switchport trunk native vlan <id>` | switches | Native VLAN |
| `switchport trunk encapsulation dot1q\|isl\|negotiate` | switches | Trunk encapsulation, before or after the mode |
| `channel-group <n> mode active\|passive\|desirable\|auto\|on` | switches | Bundle the port into port-channel `<n>`: LACP, PAgP or no protocol. The first port gives a new port-channel its settings. `no channel-group` takes the port out |
| `switchport port-security` | switches | Turn port security on; needs `switchport mode access`. The settings below only count once it is on |
| `switchport port-security maximum <n>` | switches | Number of addresses allowed; default 1 |
| `switchport port-security mac-address <address>` | switches | Allow this hardware address, such as `0256.7441.fc1f` |
| `switchport port-security mac-address sticky [<address>]` | switches | Write learned addresses to the running configuration, or type one in |
| `switchport port-security violation protect\|restrict\|shutdown` | switches | What happens to other addresses; default `shutdown` |
| `ip arp inspection trust` | switches | Do not check ARP on this port: toward routers, other switches and typed-in addresses. On a port-channel, its ports are trusted too |
| `ip arp inspection limit rate <pps>` | switches | Limit ARP on the port. Shown and saved; nothing is counted here |
| `ip dhcp snooping trust` | switches | Let DHCP server messages in on this port: the way to the real server. On a port-channel, its ports are trusted too |
| `ip dhcp snooping limit rate <pps>` | switches | Limit DHCP messages on the port. Shown and saved; nothing is counted here |
| `spanning-tree cost <cost>` | switches | Cost of reaching the root through this port. `spanning-tree vlan <list> cost <cost>` goes first |
| `spanning-tree portfast [disable]` | switches | Mark a port with a PC behind it. Ignored on trunks |
| `spanning-tree bpduguard enable\|disable` | switches | Take the port down when a switch is behind it |

`no` in front of a `switchport` or `spanning-tree` command restores the default.

### Line configuration

| Command | Effect |
|---|---|
| `password <password>` | The password of the line |
| `login` / `login local` | Ask for the line password / for a user and its password. `no login` asks for nothing |
| `transport input ssh\|telnet\|all\|none` | Which protocols the vty lines accept; `telnet ssh` together too. Default `all` |
| `exec-timeout <minutes> [<seconds>]` | Sign out after this long without input |
| `access-class <list> in` | On the vty lines: refuse connections the access list does not permit. A list that does not exist lets everyone in. `no access-class <list> in` removes it |

As on IOS, the vty lines start with `login` but no password, so they refuse telnet until one is set.
SSH needs keys and `login local` with at least one user. A client the `access-class` refuses can still
ping the device: only the vty lines refuse it.

### EtherChannel

Ports become one link when the modes at both ends go together and their cables lead to the same group
on the same switch: `active` with `active` or `passive`, `desirable` with `desirable` or `auto`, and
`on` only with `on`. Other ports stand alone, as if they were in no group.

Settings made on `interface port-channel <n>` reach its ports, `shutdown` included. A port whose mode
or VLANs differ from the port-channel is suspended and carries nothing. Spanning tree sees the bundle
as one port, with a lower cost.

### Port security

A port allows the addresses typed in and learns others until it has its maximum. A further address is a
violation. `shutdown` takes the port down for everybody behind it; `protect` and `restrict` drop only
what the refused address sends, and `restrict` counts it. `ipconfig` shows the address of a host.

### VLAN configuration

| Command | Effect |
|---|---|
| `name <name>` | Name the VLAN |

### Access list configuration

| Command | Effect |
|---|---|
| `[<seq>] permit\|deny <source>` | Standard entry |
| `[<seq>] permit\|deny ip\|icmp\|tcp\|udp\|ospf <source> [eq <port>] <destination> [eq <port>]` | Extended entry. `icmp` may end in `echo` or `echo-reply`, `tcp` in `established` |
| `remark <text>` | Comment |
| `no <seq>` / `no <entry>` | Remove one entry |

A source or destination is `any`, `host <address>`, `<address> <wildcard>` or, in a standard list,
`<address>` alone.

- The first entry that matches decides. Everything else is denied.
- A list that is empty or does not exist lets everything through.
- Connections are not remembered, so replies have to be permitted too.
- A list applied `out` does not stop what the router itself sends.
- OSPF packets are stopped too, which ends the neighbour relation. `permit ospf any any` lets them in.
- DHCP requests come from `0.0.0.0`, so an inbound list needs `permit udp any any eq bootps`.

### Address translation

A packet is translated when it arrives on an `inside` interface and leaves by an `outside` one. Static
translations come first, then the first rule whose access list permits the packet. An access list
on the outside interface therefore sees the outside addresses.

Without `overload`, every inside host the rule covers needs its own address from the pool. Hosts
get them in order of their address, whoever sends first. When the pool is used up, the rest get no
answer. Only static translations let someone outside start a connection.

### OSPF configuration

| Command | Effect |
|---|---|
| `network <address> <wildcard> area <n>` | Run OSPF on the interfaces with an address in this range. The closest match decides the area |
| `passive-interface <interface>` | Advertise its network, but look for no neighbours |
| `router-id <address>` | Name of the router in OSPF. Without it, the highest loopback address, or else the highest address |
| `default-information originate [always]` | Pass on the default route, if there is one or `always` |

`no` undoes each one. Two routers become neighbours when both run OSPF on the link, not passive, in
the same area and network, with different router IDs. The path with the lowest total cost wins and
equal paths share the traffic. The default cost is 1, 10 on `Ethernet` and 64 on `Serial`.

There are no timers: every change takes effect at once, including a new router ID.

### DHCP pool configuration

| Command | Effect |
|---|---|
| `network <address> [<mask>]` | Network the addresses come from |
| `default-router <address>` | Default gateway for the clients |
| `dns-server <address> ...` | DNS servers; clients show the first |
| `domain-name <name>` | Stored and shown, not used |

`no` undoes each one. A pool serves clients in its own network, or clients whose router passes the
request on with `ip helper-address`. Addresses in use are skipped. After a pool changes, clients have
to ask again.

## PCs and servers

Hosts are set up directly at the prompt, in user or privileged EXEC:

| Command | Effect |
|---|---|
| `ip address <address> <mask>` | Set the address |
| `ip address dhcp` | Ask for an address, gateway and DNS server; again to renew |
| `no ip address` | Clear the address. A leased one is given back with its gateway |
| `ip default-gateway <address>` | Set the default gateway |
| `ipv6 address <address>/<n>` | Set the IPv6 address |
| `ipv6 address autoconfig` | Make an address by SLAAC from what a router on the link advertises, and use that router as the gateway |
| `no ipv6 address` | Clear the IPv6 address and stop SLAAC |
| `ipv6 default-gateway <address>` | Set the IPv6 gateway; a link-local address such as `FE80::1` works |
| `ipconfig` | Show the hardware address, and address, mask, gateway and DNS server, with where they came from. With IPv6 on, also the IPv6 addresses and gateway |

## Limits

- **NTP, syslog and SNMP:** a server answers on every port, so one with the right address is an
  NTP server (stratum 1), a syslog collector or an SNMP manager. Time is synchronized as soon as
  a server is reachable, and the clock is the computer's own. No log messages or SNMP
  notifications are generated, and no SNMPv3 or NTP authentication.
- **CDP and LLDP:** neighbors are worked out from the cables and the settings at that moment, so
  timers and hold times are shown but nothing ages out. PCs and servers take no part.
- **DHCP:** when several servers answer, the nearest wins, counted in switches on the way, as a
  rogue server next to the client does. DHCP snooping drops an offer that comes in on an untrusted
  port of a switch that snoops its VLAN. No option 82 or rate limits.
- **ARP inspection:** on an untrusted port of an inspected VLAN, ARP passes only from a host with a
  DHCP lease that the switch's own snooping table has on that port. Bindings are per switch, so
  trunks between switches are trusted. No ARP access lists, `validate` checks, rate limits or
  err-disable.
- **HSRP:** version 1, without timers or `track`. NetLab keeps no timeline, so the election is the one
  routers make when they come up together, and `preempt` is shown and graded but changes nothing.
  A router whose LAN interface is down drops out, so the other takes over.
- **Interfaces:** no counters or speeds. Hardware addresses are made up from the device and port names,
  so they are the same in every session.
- **MAC address table:** filled as if every device had sent a frame, and nothing ages out. There
  are no `mac address-table static` entries, and no `clear mac address-table`.
- **Port security:** only on access ports, not on trunks or port-channels. A port learns addresses in the order
  of the devices in the lab, and the count of violations is the number of refused addresses. A port that
  was shut down recovers once the cause is gone, without `shutdown` and `no shutdown`. No aging, no
  `clear port-security`, and an address may be typed in on two ports.
- **Routes:** a next hop is required; exit interfaces are not supported.
- **Spanning tree:** always on and always converged: no timers, learning state or port priorities, and
  no root guard, loop guard or MST. Bridge addresses are made up so that the first switch of the lab wins a tie.
  Ports that BPDU guard took down recover once the switch behind them is gone.
- **EtherChannel:** switches only. No load-balancing settings, LACP priorities or limits
  on the number of ports, and speeds are not compared. `on` against a port that is not `on` gives
  two separate links instead of an error.
- **NAT:** no port forwarding (`static tcp`), `ip nat outside source`, timeouts or counters.
- **OSPF:** a router in area 0 and another area is an area border router, and passes routes
  between them (`O IA`); an area that does not touch area 0 hears nothing from outside. No stub
  areas, virtual links or `area range` summaries. The router with the highest ID is
  always the DR. No priorities, timers or authentication, and no `ip ospf <process> area <n>`.
- **Access lists:** `eq` is the only port test, and there are no match counters.
- **Services:** servers accept every TCP port, and other devices refuse.
- **DHCP:** leases do not expire, names are not resolved, and router interfaces cannot be clients.
- **`show` commands** that are not listed here, such as `show version`, do not exist yet.
