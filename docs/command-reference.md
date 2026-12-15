# Command reference

Status: every command here is **implemented** unless its row says *planned*.

## Console session experience

### Command rendering

The console renders an **inline terminal stream** (Mode B of the milestone
spec): the prompt is written inline at column 0 and the line editor owns the
rest of that row. The terminal output path stays cooked (``OPOST``/``ONLCR``
preserved) while *input* is raw — this is the structural guarantee that
prompts never accumulate horizontal offset: every ``\n`` the session writes
returns the carriage, so repeated commands stay anchored at the normal left
margin. There is no nested-container/indent rendering anywhere in the
transcript path.

Details:

- Each executed command's output is written flush-left; output blocks never
  shift the origin of subsequent prompts.
- Input longer than the terminal width wraps with a continuation indent equal
  to the prompt width (readline-style). The indent is local to the command
  being edited — after submission the transcript shows the command and its
  output normally, and the next prompt returns to column 0.
- Redraws (editing, history recall) repaint the *whole line* anchored at the
  prompt and clear stale wrapped rows, so recall never corrupts the prompt or
  the transcript.
- Layout is stable at any terminal width (verified at 80/100/120/160 columns
  via a real-pty sweep); resizes mid-session are honoured on the next render.

### Keyboard reference

| Key | Effect |
|---|---|
| printable keys | Insert into the command buffer |
| `Enter` | Execute the current buffer |
| `↑` / `↓` | Command-buffer traversal (see below) |
| `←` / `→` | Move the cursor within the line |
| `Home` / `End` (`Ctrl-A` / `Ctrl-E`) | Beginning / end of line |
| `Backspace` / `Delete` (`Ctrl-D`) | Delete before / under the cursor |
| `Ctrl-K` | Kill to end of line |
| `Ctrl-U` | Kill the whole line |
| `Ctrl-W` | Delete the previous word |
| `Ctrl-C` | Abort the current line without executing it; on an empty line, end the session |
| `Ctrl-D` | Delete under the cursor; on an empty line, end the session |

`↑`/`↓` always perform command-buffer traversal while the command input is
active — the console owns the whole input line at all times, so there is no
separate scroll-focus mode to conflict with (`Ctrl-C`/`Ctrl-L` and the editing
shortcuts above are unaffected; `Ctrl-L` is currently ignored).

### Command history (buffer traversal)

- History is chronological for the *current console session only*; it is
  in-memory and never written to disk — session files persist the network
  state, not the command buffer (decision B12).
- Only successfully submitted commands are stored; empty input and command
  errors are not.
- The buffer is bounded (`HISTORY_BUFFER_SIZE = 100`, matching the analytics
  history); oldest entries are dropped — memory cannot grow unboundedly.
- `↑` recalls the previous entry, `↓` the next; traversal never executes a
  command, and editing a recalled line never mutates the stored entry. `Enter`
  executes whatever the buffer holds — re-executing a recalled command works.
- Moving `↓` past the newest entry restores the buffer as it was before
  traversal began (empty on a fresh prompt).
- **Prefix recall**: with a non-empty input buffer, traversal is filtered to
  entries that start with it. Example: type `show`, then `↑` cycles through
  `show ...` commands only, while `configure terminal` etc. are skipped.
  With an empty buffer, traversal covers the whole history.
- Duplicate consecutive commands are **retained** (IOS-like behaviour), so
  repeated `show vlan brief` submissions all appear in traversal.

Known limitations: traversal recall matches whole-line *prefixes* only (no
substring/fuzzy search yet); `show version` is not yet implemented in the
simulator (it fails validation and is not stored in history).

## IOS-like semantics

- **Unique-prefix matching** per word: `conf t`, `conf term`, and `configure terminal` are all
  accepted; a prefix beyond the word (`conf ta`) is not. Matching is case-insensitive.
- **Ambiguity** follows real IOS: a bare `e` in EXEC modes matches both `enable` and `exit` →
  `% Ambiguous command.`
- **Mode gating**: commands are registered per configuration mode; `vlan 10` from user EXEC
  produces `% Invalid input detected at '^' marker.` with the caret under the offending token
  (brief §10).
- **Global commands in sub-modes**: as on IOS, `interface`, `vlan` and `hostname` also work from
  interface and VLAN configuration, so there is no need to `exit` between blocks.
- **Comments**: a line starting with `!` is ignored, so configurations can be pasted as they are.
- **Device gating**: `vlan` / `name` are registered only on switches — on a router they are simply
  not commands, so they yield invalid input rather than a runtime error.
- Input that ends mid-command (`conf` alone, `hostname` without a name) yields
  `% Incomplete command.`

## Terminal presentation

All command output flows through one presentation layer (`netlab.cli.ui`) —
a single rich printer plus a fixed message vocabulary, in the spirit of
[Argenta](https://argenta.wiki/)'s system messages and dividing lines:

- **System messages**: `info`/`success` on stdout, `warning`/`error` on
  stderr. Errors always carry one `Error: ` prefix, and every command reports
  domain failures through the same handler (`ui.fail` → exit 1) — an unknown
  scenario id or a missing session prints a single line, never a Python
  traceback.
- **Dividing lines** structure the output: a static full-width `─` rule
  (capped at 80 columns) opens each section and separates `netlab list`
  entries; a dynamic rule is fitted to the longest line it frames.
- **Sessions open and close with a frame**: `start`/`console`/`resume` print a
  welcome banner (title, device, difficulty, objectives) framed by fitted
  rules plus dim tip lines naming the quit keys and stating that quitting
  saves; every exit path — `exit`, `Ctrl-C`/`Ctrl-D`, pipe EOF — persists the
  final state first, then ends with `Session ended — progress saved.` and the
  `netlab resume <id>` hint.
- **Verbatim and colour-safe**: rich markup parsing and auto-highlighting are
  disabled (a `[beginner]` tag or `ccna-vlan-001` renders literally), the
  library never re-wraps lines (the terminal wraps instead), and redirected
  output contains no ANSI escapes; TTY sessions get colours, with `NO_COLOR`
  honoured.

`tests/unit/test_cli_ui.py` pins this contract.

## `netlab` application commands

| Command | Description | Status |
|---|---|---|
| `netlab version` | Print the NetLab CLI version | ✅ implemented |
| `netlab list` / `netlab scenarios` | List available scenarios; invalid files are reported and skipped. In a terminal this is a table with saved scores (`--diagram` adds the topology diagrams). When piped it is plain text with the diagrams (`--no-diagram` hides them) | ✅ `netlab list` implemented |
| `netlab console --scenario <id> --device <host>` | Interactive IOS-like session on one device of a scenario | ✅ implemented |
| `netlab start <scenario>` | Load a scenario and start a managed lab session | ✅ implemented |
| `netlab tui <id> [--device D]` | Open a lab full screen: network (● working link, ○ down), objectives and console. Continues saved progress if there is any. F1 help, F2 switch device, F5 submit, F6 submit with hints. F3 shows or hides the side panels, which start hidden below 116 columns. The last submitted score stays on screen; Page Up/Down scroll; Ctrl-Q quits. Needs a terminal | ✅ implemented |
| `netlab devices --scenario-id <id>` | List a scenario's devices and interfaces, followed by its topology diagram | ✅ implemented |
| `netlab status [scenario]` | List every saved session, or detail one (device, save time, the score its saved state earns now, next-step hints) | ✅ implemented |
| `netlab assess` / `netlab submit` | Run deterministic grading, show assessment; `--hints` adds the fixes | ✅ implemented (top-level `assess`; `submit` inside a session) |
| `netlab save` / `netlab resume` | Create a session file / restore a session (progress itself auto-saves on exit) | ✅ implemented |
| `netlab reset [--soft|--hard]` | Restore initial state / delete session | ✅ implemented |
| `netlab progress [scenario]` | First, best and last score per lab, and topics with the weakest first. With an id, every submit of that lab and what it lost points on | ✅ implemented |

### Where labs come from

Every command that reads labs takes `--scenarios-dir`. Without it, NetLab uses a
`scenarios/` folder in the current directory if there is one, otherwise the labs
that come with it, so commands work from any folder.

### Session persistence

Sessions are JSON files (one per scenario id) under
`~/.local/share/netlab/sessions/`, overridable via `NETLAB_SESSIONS_DIR`
(decision B12):

- **Auto-save while working**: the state is written after every accepted
  command, so a closed terminal or killed process keeps everything up to the
  last one. A failed autosave warns once and the session continues. Files are
  replaced in one step; an interrupted write leaves the previous save intact.
- **Starting never overwrites**: `netlab start` / `netlab console` refuse when
  the lab already has a save and point at `netlab resume <id>`. `--fresh`
  discards the save and starts over.
- **Resume returns to the last device**: the save records the device the
  session was on, including after `connect`.
- **One session per lab**: opening or resetting a lab that is open in another
  terminal is refused, because each session saves the whole network. `status`
  and `assess` still work.
- **Renaming is safe**: sessions, links and grading identify a device by its
  scenario name (`Device.node_id`). `hostname` only changes the prompt and
  configuration, so `--device` always takes the scenario name.
- **Auto-save on exit**: every termination path — `exit` at the `>` prompt,
  `Ctrl-C`/`Ctrl-D` on an empty line, pipe EOF — writes the session's *final*
  network state to disk before the farewell renders. A failed save surfaces
  as an error and suppresses the farewell, so "progress saved" is never
  claimed unless it is true.
- `netlab save <id>` only *creates* a session from the scenario's initial
  state (e.g. to `assess` before starting). It never overwrites an existing
  file — live progress is safe from it; use `netlab reset` to start over.
- `netlab status` lists saved sessions (device, save time, scenario title;
  unreadable files are flagged and exit 1) or, with an id, details one:
  device, save time, current score of the saved state, and the
  resume/assess/reset commands to run next.
- `netlab reset <id>` soft-resets (pristine state, keeping the recorded
  device hostname) or `--hard` deletes; `--all` acts on every saved
  session. A soft `--all` leaves a session untouched, reports it and exits 1
  when its scenario is not found in `--scenarios-dir`.
- Command buffers are deliberately not persisted (see "Command history").

### Submit history

Every `submit`, `assess` (also `netlab assess`) and F5/F6 in `netlab tui` is added to
`history.sqlite3` in the sessions directory. It stays on this computer.

- Looking does not count: `netlab list` and `netlab status` show scores without adding a submit.
- `netlab reset`, `--hard` and `start --fresh` keep the history. Delete the file to clear it.
- **Now** in the topics table uses the latest submit of each lab; **Lost points in** counts all
  submits. Every check in a troubleshooting lab counts towards the topic Troubleshooting.
- If the history cannot be written, the report is still shown, with a warning.

### Topology diagrams

`netlab list --diagram` renders an ASCII topology diagram of every scenario
(when piped, this is the default), starting a lab shows its diagram, and `netlab devices` prints the same
drawing under `Topology:` after the interface list. The renderer
(`netlab.diagram.render_diagram`) is deterministic and dependency-free:

- one box per device — hostname and device kind — in declaration order;
- one cable row per link: a drop from each endpoint's box centre joined by a
  horizontal run. Junction glyphs are exact: `└ ┘` where a cable turns into
  its box, `├ ┤` where a box's drop continues to a deeper link (a shared
  trunk), `┼` where a cable *crosses* another device's drop without
  connecting, and `─` where a cable passes over a drop that ended above it;
- a cabling legend mapping every `HOST:Interface` pair below the drawing.

Output carries no trailing whitespace and is stable for a given topology.
Lab topologies are small; the drawing assumes it fits the terminal (single
row of boxes, no wrapping).

Example (`netlab list`, scenario `ccna-vlan-001`):

      ┌────────┐  ┌────────┐  ┌────────┐  ┌────────┐
      │   R1   │  │  SW1   │  │  PC-A  │  │  PC-B  │
      │ router │  │ switch │  │   pc   │  │   pc   │
      └────┬───┘  └────┬───┘  └────┬───┘  └────┬───┘
           └───────────┤           │           │
                       ├───────────┘           │
                       └───────────────────────┘

      Links:
        R1 Gi0/0/0 ↔ SW1 Gi0/1
        SW1 Gi0/2 ↔ PC-A Ethernet0
        SW1 Gi0/3 ↔ PC-B Ethernet0

## IOS-like device commands (milestone 1)

### Any mode

| Command | Effect | Status |
|---|---|---|
| `connect <device>` | Move the session to another device of the lab (`conn r1` works). Not an IOS command: it stands for moving the console cable, so each device keeps its mode. Takes the scenario name, even after `hostname` | ✅ implemented |
| `connect` | List the lab's devices | ✅ implemented |

### EXEC (user)

| Command | Effect | Status |
|---|---|---|
| `enable` | Enter privileged EXEC | ✅ implemented |
| `disable` | Return to user EXEC | ✅ implemented |
| `exit` | Leave device session (user EXEC) | ✅ implemented |
| `help` / `?` | List commands available in the current mode | ✅ implemented |

### Privileged EXEC

| Command | Effect | Status |
|---|---|---|
| `configure terminal` | Enter global configuration | ✅ implemented |
| `exit` | Return to user EXEC | ✅ implemented |
| `show running-config` | Render configuration from live state | ✅ implemented |
| `show startup-config` | Render saved configuration snapshot | ✅ implemented |
| `show vlan brief` | VLAN table incl. port membership (trunks under native VLAN) | ✅ implemented |
| `show interfaces [<if>]` | State, description, IPv4 address and 802.1Q tag per interface. No counters, MAC addresses or speeds: they are not simulated | ✅ implemented |
| `show interfaces trunk` | Trunk ports: mode/encapsulation/status, allowed-and-active VLANs | ✅ implemented |
| `show ip interface brief` | Interface IPv4 + up/down table (derived operational state) | ✅ implemented |
| `show ip route` | Routing table of a router: connected, local and static routes in use, as `[distance/metric]`. A route whose next hop cannot be reached is left out | ✅ implemented (routers) |
| `ping <addr>` | Five echos, `!` answered or `.` lost. Works on every device, in both EXEC modes and with `do`. Follows VLANs, trunks, subinterfaces, default gateways and static routes, there and back. When routes share traffic equally, all of them have to work. Gives no reason for a failure | ✅ implemented |
| `show ip dhcp binding` | Addresses handed out, with the client's name in place of a hardware address. Leases do not expire | ✅ implemented (routers) |
| `clear ip dhcp binding *\|<addr>` | Forget leases; clients keep their address until they ask again | ✅ implemented (routers, privileged EXEC) |
| `show access-lists [<name>]` / `show ip access-lists` | Access lists of a router with sequence numbers. No match counters: traffic is not simulated | ✅ implemented (routers) |
| `telnet <addr> [<port>]` | Test whether a TCP port answers (default 23): `Open`, refused or timed out. Services are not modelled, so a server accepts every port and other devices refuse. Works on every device and with `do` | ✅ implemented |
| `show mac address-table` | MAC table (populated once L2 simulation exists) | ⏳ planned |
| `copy running-config startup-config` | Snapshot running state into startup-config | ✅ implemented (privileged EXEC) |
| `assess` / `submit` `[--hints]` | Run the deterministic grader against current state and render the assessment report. `--hints` adds how to fix each lost point | ✅ implemented (privileged EXEC; requires a scenario-backed session) |

### Global configuration

| Command | Effect | Status |
|---|---|---|
| `hostname <name>` | Rename device (validated) | ✅ implemented |
| `interface <if>` | Enter interface config (accepts `gi0/1` and `gi 0/1`) | ✅ implemented |
| `vlan <id>` | Create/select VLAN → VLAN config mode (switches) | ✅ implemented |
| `no vlan <id>` | Delete a VLAN (not VLAN 1). Ports assigned to it keep the assignment, as on IOS | ✅ implemented |
| `ip route <network> <mask> <next-hop> [<distance>]` | Add a static route; `0.0.0.0 0.0.0.0` is the default route, and a higher distance makes a backup. Exit interfaces are not supported | ✅ implemented (routers) |
| `no ip route <network> <mask> [<next-hop> [<distance>]]` | Remove the routes that match | ✅ implemented (routers) |
| `access-list <number> permit\|deny\|remark ...` | Add to a numbered list: 1-99 and 1300-1999 standard, 100-199 and 2000-2699 extended | ✅ implemented (routers) |
| `no access-list <number>` | Delete the whole list | ✅ implemented (routers) |
| `ip access-list standard\|extended <name>` | Edit a named or numbered list in its own mode; `no` deletes it | ✅ implemented (routers) |
| `ip dhcp excluded-address <first> [<last>]` | Addresses DHCP must not hand out; `no` undoes it | ✅ implemented (routers) |
| `ip dhcp pool <name>` | Configure an address pool in its own mode; `no` deletes it and its leases | ✅ implemented (routers) |
| `do <command>` | Run `show`, `ping`, `telnet`, `copy`, `assess` or `submit` from any configuration mode | ✅ implemented |
| `exit` / `end` | Leave mode / all configuration modes | ✅ implemented |

### Access list configuration

| Command | Effect | Status |
|---|---|---|
| `[<seq>] permit\|deny <source>` | Standard entry. A source is `any`, `host <addr>`, `<addr>` or `<addr> <wildcard>` | ✅ implemented |
| `[<seq>] permit\|deny ip\|icmp\|tcp\|udp <source> [eq <port>] <destination> [eq <port>]` | Extended entry. `icmp` may end in `echo` or `echo-reply`, `tcp` in `established`. Of the port tests only `eq` is supported | ✅ implemented |
| `remark <text>` | Comment | ✅ implemented |
| `no <seq>` / `no <entry>` | Remove one entry | ✅ implemented |

The first matching entry decides and everything else is denied, except that a list without
entries, or one that does not exist, lets everything through. Connections are not remembered, so
replies have to be permitted too. A list applied `out` does not stop what the router itself sends.

### DHCP pool configuration

| Command | Effect | Status |
|---|---|---|
| `network <addr> [<mask>]` | Network the addresses come from (mask or `/prefix`) | ✅ implemented |
| `default-router <addr>` | Default gateway for the clients | ✅ implemented |
| `dns-server <addr> ...` | DNS servers; clients show the first | ✅ implemented |
| `domain-name <name>` | Stored and shown, not used | ✅ implemented |

`no` undoes each one. A pool serves clients on an interface in its network, or whose request is
passed on from there by `ip helper-address`. Addresses in use are skipped. A changed pool does
nothing for a client until it asks again, and an inbound access list can stop the request.

### VLAN configuration

| Command | Effect | Status |
|---|---|---|
| `name <name>` | Set VLAN name | ✅ implemented |
| `exit` | Return to global config | ✅ implemented |

### Interface configuration

| Command | Effect | Status |
|---|---|---|
| `description <text>` | Set description (free text) | ✅ implemented |
| `shutdown` / `no shutdown` | Administrative state | ✅ implemented |
| `switchport mode access` | Access mode | ✅ implemented (switches) |
| `switchport access vlan <id>` | Assign access VLAN (auto-creates missing VLAN, decision B6; does **not** imply mode) | ✅ implemented |
| `switchport mode trunk` | Trunk mode | ✅ implemented (switches) |
| `switchport trunk allowed vlan <list>` | Replace list; IOS verbs `all`/`add`/`remove`/`except` supported | ✅ implemented |
| `switchport trunk native vlan <id>` | Set native VLAN | ✅ implemented |
| `switchport trunk encapsulation dot1q\|isl\|negotiate` | Trunk encapsulation; accepted before or after `switchport mode trunk` | ✅ implemented |
| `no switchport mode` / `access vlan` / `trunk allowed vlan` / `trunk native vlan` / `trunk encapsulation` | Restore that default | ✅ implemented |
| `ip address <addr> <mask>` | Configure IPv4 on L3 interface/subinterface (mask or `/prefix`). Refuses wildcard masks and network, broadcast, multicast and loopback addresses | ✅ implemented |
| `no ip address` | Clear IPv4 | ✅ implemented |
| `ip helper-address <addr>` | Pass DHCP requests arriving here on to this server; may be repeated | ✅ implemented (routers) |
| `ip access-group <name> in\|out` | Apply an access list to the interface; `no` takes it off | ✅ implemented (routers) |
| `encapsulation dot1q <vlan>` | 802.1Q tag on router subinterfaces | ✅ implemented |
| `exit` | Return to global config | ✅ implemented |

Commands are only implemented when their effects are represented correctly in network state —
`show` output must always be rendered from that state, never hard-coded. `show` commands are
available in both EXEC modes; `copy running-config startup-config` requires privileged EXEC.
From a configuration mode, use `do show ...`, as on a real device.

## End-host commands (decision B9)

PCs and servers accept a minimal, non-mode-based surface (mirroring Packet Tracer's IP
Configuration utility):

| Command | Effect | Status |
|---|---|---|
| `ip address <addr> <mask>` | Address the host's first interface | ✅ implemented |
| `ip address dhcp` | Ask for an address, gateway and DNS server by DHCP; again to renew | ✅ implemented |
| `no ip address` | Clear the address; a leased one is given back with its gateway | ✅ implemented |
| `ipconfig` | Show address, mask, gateway, DNS server and whether they came from DHCP | ✅ implemented |
| `ip default-gateway <addr>` | Set the default gateway | ✅ implemented |

## IOS-style error behaviour (educational consistency)

```text
% Invalid input detected at '^' marker.
% Incomplete command.
% Ambiguous command.
% Invalid interface type and number.
```

A rejected command changes nothing: the session restores the device to its state
before the command.

Exact IOS fidelity is not the goal; consistent, explainable behavior is.
