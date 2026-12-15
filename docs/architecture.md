# Architecture

NetLab CLI is a terminal-first CCNA laboratory. The architecture separates three concerns that must
never be conflated:

1. **Deterministic simulation** — an authoritative network state mutated only by parsed IOS-style
   commands.
2. **Deterministic grading** — validators that compare state against scenario requirements.
3. **AI instruction** — an explanation layer that consumes structured assessment evidence and never
   decides correctness or mutates state.

## Authoritative chain

```text
Student commands
      ↓
CLI parser
      ↓
Network state mutation
      ↓
Network state            (single source of truth)
      ↓
Verification  (show commands rendered from state)
      ↓
Deterministic grading
      ↓
Structured assessment
      ↓
AI explanation
```

## Layering

```text
CLI (Typer/Rich)
 |
 v
Application services (sessions, orchestration)
 |
 v
IOS CLI engine (mode state machine, parser, command registry)
 |
 v
Domain model (devices, network)  ←  NetworkState (authoritative aggregate)
 |
 v
Verification engine ── Grading engine ── AI instructor
```

Domain objects never depend on the terminal UI; the CLI depends on the domain, never the reverse.

## Module map

| Module | Responsibility | Status |
|---|---|---|
| `netlab.core` | Shared primitives: configuration modes, `Command`, error taxonomy | ✅ implemented |
| `netlab.devices` | `Device`, `Switch`, `Router`, `Host`, `Interface`, `VLAN`, configuration snapshots | ✅ implemented |
| `netlab.network` | `Endpoint`, `Link`, `Topology` (validated), `NetworkState` aggregate, `reachability` (who can ping whom, derived from state) | ✅ implemented |
| `netlab.cli` | Typer application, `netlab` console script, verbatim console writer (inline prompts), presentation layer (`netlab.cli.ui`) | ✅ `version`/`list`/`devices`/`start`/`console`/`save`/`resume`/`reset`/`status`/`assess` |
| `netlab.ios` | Mode state machine, parser, command registry, IOS-style errors; console loop with raw-input/cooked-output line editor (prompt-anchored redraws, ↑/↓ command-buffer traversal with prefix recall) and show renderers | ✅ stage 3 implemented + milestone: console rendering & buffer traversal |
| `netlab.scenarios` | Scenario schema, YAML loader, fail-early validation, initial-state builder | ✅ implemented |
| `netlab.grading` | Deterministic engine: requirement→validator registry, `Assessment` model, scoring, report renderer; golden/negative gated | ✅ implemented |
| `netlab.verification` | Show renderers (`show vlan brief`, `show interfaces trunk`, `show ip interface brief`, running/startup config) generated from state | ✅ core renderers implemented; expanding with simulation |
| `netlab.persistence` | Session save/resume (JSON, decision B12), auto-save after every command and on exit, `netlab status`; later SQLite records | ✅ implemented |
| `netlab.telemetry` | Submit history (SQLite, decision B12) and standing per topic, for `netlab progress`; command history later | ✅ submit history implemented |
| `netlab.instructor` | AI instructor consuming structured assessment evidence (Phase 6) | ⏳ deferred |
| `netlab.cml` | CML/hardware execution backends (Phase 9+) | ⏳ deferred |

Modules are created only when they have a defined responsibility (no placeholder packages).

## Domain concepts

- **Device** — `node_id` (fixed scenario name used by links, grading and saves), hostname
  (configurable, IOS rules), device type, interfaces, startup-config snapshot. Subclasses:
  `Switch` (VLAN database), `Router`, `Host` (PC/Server, default gateway).
- **Interface** — canonical long name (`GigabitEthernet0/1`, `GigabitEthernet0/0/0.10`, `Vlan10`),
  description, administrative state, switchport mode/access/native/allowed VLANs, IPv4
  address/prefix, and for subinterfaces: parent interface + 802.1Q encapsulation VLAN.
- **VLAN** — id (1–4094), name, status. Every switch starts with VLAN 1 (`default`).
- **Link** — two endpoints (device + canonical interface) and link status. Topology validation
  guarantees endpoints exist and each interface belongs to at most one link.
- **Topology** — devices + links; computes derived operational state
  (`interface_is_up = admin up ∧ connected ∧ link up ∧ far end admin up`;
  loopbacks are up unless shut, VLAN interfaces follow their VLAN's ports).
- **NetworkState** — the authoritative aggregate handed to verification, grading, and (later)
  the AI instructor.
- **Config** — frozen snapshot of a device's configuration; startup-config is one of these, captured
  by `copy running-config startup-config` (a future `reload` restores it).

## Running vs startup configuration

The network state is authoritative. `show running-config` is *rendered* from live state by the
verification module. `startup-config` is a frozen snapshot (`Config`); `show startup-config`
reconstructs the device from that snapshot and renders it with the same renderer as the running
config, so neither output is ever synthesized independently. Mutation after
`copy running-config startup-config` cannot affect the snapshot (verified by tests).

## Future backends

The grading engine consumes normalized state, not raw CLI text (doc §49). The simulator produces
`NetworkState` directly; CML and SSH/Netmiko hardware backends will parse device output into the same
normalized state, so one grader serves all execution backends.
