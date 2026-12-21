# Architecture

NetLab keeps three things apart:

1. **Simulation.** One network state, changed only by commands.
2. **Grading.** Checks that compare that state with what the lab asks for.
3. **Presentation.** The console, the full-screen app and the reports. They show results and decide
   nothing.

```text
commands → parser → handlers → NetworkState ─┬→ show, ping, telnet
                                             └→ grader → Assessment → report
```

## Rules

- `NetworkState` is the only source of truth. `show` output is rendered from it and never stored or
  hard-coded.
- The domain (`devices`, `network`) knows nothing about the terminal or the grader.
- The grader reads state, never command text or `show` output.
- The same state always gives the same output and the same score: no randomness, and no clock.
- A command applies completely or not at all.
- A package is created when it has something to do; there are no placeholders.

## Modules

| Module | Responsibility |
|---|---|
| `netlab.core` | Configuration modes, device types, `Command` and the error classes |
| `netlab.devices` | `Switch`, `Router`, `PC`, `Server`, interfaces, VLANs, access lists and DHCP settings |
| `netlab.network` | `Topology` (also which ports form an EtherChannel) and `NetworkState`; `switching` floods frames by VLAN, `spanning_tree` picks the root and blocks redundant ports, `ospf` finds neighbours and shortest paths, `routing` builds routing tables, `nat` translates addresses, `reachability` follows traffic, `ping_path` lists the cables a ping crosses, `dhcp` finds an address for a host |
| `netlab.ios` | The command line: parser, modes, handlers, error messages and the line editor |
| `netlab.verification` | Text of the `show` commands, `ping` and `telnet` |
| `netlab.scenarios` | The lab format, the YAML loader and the starting state |
| `netlab.grading` | Checks, scoring and the plain-text report. See [Grading](grading.md) |
| `netlab.persistence` | Saved sessions (JSON) and the lock that keeps a lab open only once |
| `netlab.telemetry` | Submit history (SQLite) and topics, for `netlab progress` |
| `netlab.diagram` | ASCII topology diagrams, and the network maps of the full-screen app (`network_map`) |
| `netlab.cli` | The `netlab` commands (`app`), messages (`ui`), framed screens (`panels`) and the full-screen app (`startscreen`, `fullscreen`) |

## Domain

- **Device.** `node_id` is the name from the lab and never changes; links, saves and grading use it.
  `hostname` is configuration.
- **Interface.** Stored under its full IOS name (`GigabitEthernet0/1`, `GigabitEthernet0/0/0.10`,
  `Vlan10`), with its switchport, address and access list settings.
- **Topology.** Devices and links. Works out whether an interface is up: enabled, connected, and the
  other end enabled too. Loopbacks are up unless shut, and VLAN interfaces follow their VLAN's ports.
- **Startup configuration.** A frozen copy made by `copy running-config startup-config`, rendered by
  the same code as the running configuration.

## How traffic is followed

`netlab.network.reachability` walks a packet from device to device. It finds the route or gateway,
floods the frame through switches by VLAN, checks tags and access lists, and then does the same for
the reply. It stops at the first obstacle and describes it.

`ping`, `telnet`, the `connectivity` and `access_policy` checks and DHCP all use this walk, so the
hint after a failed check is always the reason the traffic really fails.

## Running a command

1. `CommandRegistry` finds the command for the current mode and checks its arguments. An error
   carries the position for the `^` marker.
2. The session runs the handler. If it fails, the device is put back as it was.
3. The session file is written.

Each device type registers its own commands (`netlab.ios.commands.build_registry`), so a switch
command on a router is simply unknown.

## Terminal output

- All `netlab` output goes through `netlab.cli.ui`. Errors are one line starting with `Error: `, with
  exit code 1 and never a traceback.
- Markup is disabled, so text such as `[beginner]` is printed as it is. Piped output has no colour
  codes.
- The console reads raw keys but leaves the terminal's output processing on. Prompts therefore always
  start in the first column, and the editor redraws the whole line after each key.
- The full-screen app uses the same session class and save file as the console.

## Later

The grader reads normalized state, so a backend for Cisco Modeling Labs or real devices only has to
produce a `NetworkState`.

`netlab.instructor` explains an `Assessment` after the fact: it lists each lost requirement with the
grader's findings and fix, and asks a local model under Ollama for one sentence on why it matters,
one requirement at a time. It never reads the network,
grades or changes anything, and the full-screen app calls it in a thread, only for the last
submit.
