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

`netlab tui` shows the network (● working link, ○ down), the objectives and the console together.

| Key | Effect |
|---|---|
| `F1` | Help |
| `F2` | Switch device |
| `F3` | Show or hide the side panels. They start hidden below 116 columns |
| `F4` | Show the objectives in the console, for when the panel is hidden or too short |
| `F5` / `F6` | Submit / submit with hints. The last score stays on screen |
| `Page Up` / `Page Down` | Scroll the console |
| `Ctrl-Q` | Quit; progress is saved |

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
| `do <command>` | In a configuration mode, run `show`, `ping`, `telnet`, `copy`, `assess` or `submit` |

### EXEC

`show`, `ping` and `telnet` work in user and privileged EXEC; the others need privileged EXEC.

| Command | Devices | Effect |
|---|---|---|
| `enable` / `disable` | all | Enter / leave privileged EXEC |
| `configure terminal` | all | Enter global configuration |
| `show running-config` | all | The current configuration |
| `show startup-config` | all | The configuration saved with `copy` |
| `show interfaces [<interface>]` | all | State, description, address and 802.1Q tag |
| `show ip interface brief` | all | Addresses and state, one line each |
| `show vlan brief` | switches | VLANs and their ports. Trunks are listed under their native VLAN |
| `show interfaces trunk` | switches | Trunks, with their native and allowed VLANs |
| `show ip route` | routers | Connected, local and static routes in use. A route whose next hop cannot be reached is left out |
| `show access-lists [<name>]` | routers | Access lists with sequence numbers. Also `show ip access-lists` |
| `show ip dhcp binding` | routers | Addresses handed out, with the client's name |
| `clear ip dhcp binding *\|<address>` | routers | Forget leases. Clients keep their address until they ask again |
| `ping <address>` | all | Five echos: `!` answered, `.` lost |
| `telnet <address> [<port>]` | all | Test a TCP port (default 23): open, refused or timed out |
| `copy running-config startup-config` | all | Save the configuration |
| `submit` / `assess` | all | Grade the lab. `--hints` adds how to fix each lost point |

`ping` has to succeed there and back. When routes share traffic, all of them have to work.

### Global configuration

| Command | Devices | Effect |
|---|---|---|
| `hostname <name>` | all | Rename the device |
| `interface <interface>` | all | Configure an interface; `gi0/1` and `gi 0/1` both work. Creates subinterfaces, loopbacks and VLAN interfaces |
| `vlan <id>` | switches | Create or configure a VLAN. `no` deletes it; its ports keep the assignment |
| `ip route <network> <mask> <next-hop> [<distance>]` | routers | Add a static route. `0.0.0.0 0.0.0.0` is the default route, and a higher distance makes a backup. `no` removes the routes that match |
| `access-list <number> permit\|deny\|remark ...` | routers | Add to a numbered list: 1-99 and 1300-1999 are standard, 100-199 and 2000-2699 extended. `no access-list <number>` deletes the whole list |
| `ip access-list standard\|extended <name>` | routers | Edit a list in its own mode; `no` deletes it |
| `ip dhcp excluded-address <first> [<last>]` | routers | Addresses DHCP must not hand out; `no` undoes it |
| `ip dhcp pool <name>` | routers | Configure an address pool; `no` deletes it and its leases |

### Interface configuration

| Command | Devices | Effect |
|---|---|---|
| `description <text>` | all | Describe the interface |
| `shutdown` / `no shutdown` | all | Turn the interface off / on |
| `ip address <address> <mask>` | all | Set the address; the mask may be `/24`. `no ip address` clears it |
| `encapsulation dot1q <vlan>` | routers | 802.1Q tag of a subinterface |
| `ip access-group <name> in\|out` | routers | Apply an access list; `no` takes it off |
| `ip helper-address <address>` | routers | Pass DHCP requests on to this server; may be repeated. `no` removes one, or all |
| `switchport mode access\|trunk` | switches | Port mode |
| `switchport access vlan <id>` | switches | Access VLAN, created if needed. Does not set the mode |
| `switchport trunk allowed vlan <list>` | switches | Allowed VLANs. Also `all`, `add`, `remove` and `except` |
| `switchport trunk native vlan <id>` | switches | Native VLAN |
| `switchport trunk encapsulation dot1q\|isl\|negotiate` | switches | Trunk encapsulation, before or after the mode |

`no` in front of a `switchport` command restores the default.

### VLAN configuration

| Command | Effect |
|---|---|
| `name <name>` | Name the VLAN |

### Access list configuration

| Command | Effect |
|---|---|
| `[<seq>] permit\|deny <source>` | Standard entry |
| `[<seq>] permit\|deny ip\|icmp\|tcp\|udp <source> [eq <port>] <destination> [eq <port>]` | Extended entry. `icmp` may end in `echo` or `echo-reply`, `tcp` in `established` |
| `remark <text>` | Comment |
| `no <seq>` / `no <entry>` | Remove one entry |

A source or destination is `any`, `host <address>`, `<address> <wildcard>` or, in a standard list,
`<address>` alone.

- The first entry that matches decides. Everything else is denied.
- A list that is empty or does not exist lets everything through.
- Connections are not remembered, so replies have to be permitted too.
- A list applied `out` does not stop what the router itself sends.
- DHCP requests come from `0.0.0.0`, so an inbound list needs `permit udp any any eq bootps`.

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
| `ipconfig` | Show address, mask, gateway and DNS server, and where they came from |

## Limits

- **Interfaces:** no counters, MAC addresses or speeds.
- **Routes:** a next hop is required; exit interfaces are not supported.
- **Access lists:** `eq` is the only port test, and there are no match counters.
- **Services:** servers accept every TCP port, and other devices refuse.
- **DHCP:** leases do not expire, names are not resolved, and router interfaces cannot be clients.
- **`show` commands** that are not listed here, such as `show version` and
  `show mac address-table`, do not exist yet.
