# Changelog

All notable changes to NetLab CLI are documented here.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows
[SemVer](https://semver.org/).

## [Unreleased]

### Added
- OSPF between areas: a router in area 0 and another area is an area border router and passes
  routes between them, shown as `O IA`; a default route reaches every area. `show ip protocols`
  says whether a router is an area border router, and lists its areas.
- A lab on it, `ccna-ospf-002`, an `ospf_area` requirement, and `inter_area` for `ospf_route`.
- NTP, syslog and SNMP on routers and switches: `ntp server`, `ntp master`, `clock timezone`,
  `logging host`, `logging trap`, `logging buffered`, `snmp-server community` with an access
  list, location, contact and notification hosts; `show ntp`, `show clock`, `show logging` and
  `show snmp`. Time, logs and SNMP reads work only when the network carries them.
- `ip default-gateway` on switches, for their own traffic to other networks.
- A lab on them, `ccna-mon-001`, and `ntp`, `syslog` and `snmp` requirements.
- CDP and LLDP on routers and switches: `cdp run`, `cdp enable`, `lldp run`, `lldp transmit`,
  `lldp receive`, their timers, and `show cdp` and `show lldp` with `neighbors [detail]`.
- A lab on them, `ccna-cdp-001`, and a `discovery` requirement.
- Dynamic ARP inspection on switches: `ip arp inspection vlan`, `validate`, trusted ports and
  rate limits, and `show ip arp inspection [interfaces]`. ARP that the DHCP snooping bindings do
  not back is dropped on untrusted ports, so a host cannot answer for another's address.
- A lab on it, `ccna-dai-001`, and an `arp_inspection` requirement.
- DHCP snooping on switches: `ip dhcp snooping`, its VLANs, trusted ports and rate limits, and
  `show ip dhcp snooping [binding]`. Offers that come in on an untrusted port are dropped.
- A lab on DHCP snooping, `ccna-snoop-001`, a `dhcp_snooping` requirement, and `server`
  for `dhcp_client`.

### Changed
- OSPF routes now cross areas through area border routers, where before each area kept its own.
- When several DHCP servers answer, the nearest one wins instead of the first by name.
- HSRP on routers: `standby` with a virtual address, priority and preempt, and `show standby`.
  The active router answers for the virtual address, and the standby one takes over when its
  interface goes down.
- A lab on HSRP, `ccna-hsrp-001`, and an `hsrp` requirement for lab authors.
- IPv6 on routers and hosts: global, EUI-64 and link-local addresses, `ipv6 enable`,
  `ipv6 unicast-routing`, static routes, SLAAC with `ipv6 address autoconfig`, `ping` to IPv6
  addresses, `show ipv6 interface brief` and `show ipv6 route`. Hosts can start with commands in
  `initial_state`.
- A lab on IPv6, `ccna-ipv6-001`, and `ipv6_address`, `ipv6_route` and `ipv6_autoconfig`
  requirements, with `ipv6: true` for `connectivity`.
- Device access on routers and switches: `enable secret`, `username`, `service password-encryption`,
  `ip domain-name`, `crypto key generate rsa`, `ip ssh version 2`, `line console 0` and `line vty`
  with `password`, `login`, `transport input`, `access-class` and `exec-timeout`, `show ip ssh`,
  and an `ssh -l` client on every device. Switches take access lists, for `access-class`.
  Routers and switches now take telnet and SSH as their vty lines allow.
- A lab on SSH and device hardening, `ccna-ssh-001`, and `remote_access` and `device_hardening`
  requirements for lab authors.
- An instructor in `netlab tui`: after a submit, `F8` lists each lost requirement with what the
  grader found and how to fix it, and a local model under Ollama adds one sentence on why it
  matters. It needs no new package and never changes the score.
- Network maps in `netlab tui`, with routers on top and hosts under the device they are plugged
  into. In a lab the map stays above the console and shows which cables are up;
  `F7` hides it. The start screen draws the chosen lab.
- Port security on switches: `switchport port-security` with a maximum, typed-in and sticky addresses
  and the violation modes `protect`, `restrict` and `shutdown`, and `show port-security`.
- A second exam, `ccna-exam-002`: EtherChannel, spanning tree, port security, OSPF and NAT in
  one network with two sites.
- A troubleshooting lab with four switching faults, `ccna-tshoot-006`.
- A lab on port security, `ccna-portsec-001`, and a `port_security` requirement for lab authors.
- `interface range`, with ranges and lists of interfaces.
- Hardware addresses on every interface, in `show interfaces` and `ipconfig`, and
  `show mac address-table` on switches.
- EtherChannel on switches: `channel-group` with LACP, PAgP or `on`, `interface port-channel` and
  `show etherchannel summary`. Spanning tree treats a bundle as one link.
- A lab on EtherChannel, `ccna-bundle-001`, and an `etherchannel` requirement for lab authors.
- A `ping` in `netlab tui` travels over the map, there and back, and shows where it was lost.
- Labs on spanning tree (`ccna-stp-001`), switch management (`ccna-mgmt-001`), subnetting
  (`ccna-subnet-001`) and backup routes (`ccna-route-002`).
- `stp_root` and `stp_edge` requirements for lab authors, and `without` on `connectivity` and
  `static_route` to grade what happens when a cable is pulled out.
- The command line of `netlab tui` follows the last output instead of staying at the bottom.
- `netlab tui` without a lab opens a start screen with the NetLab logo and your overall
  progress: every lab with its level and score, and what the chosen one is about. Leaving a lab leads back to it.
- A troubleshooting lab with four OSPF and NAT faults, `ccna-tshoot-005`.
- Spanning tree on switches, per VLAN: `spanning-tree vlan` with `priority` or `root primary`,
  costs, PortFast and BPDU guard, and `show spanning-tree`. `show interfaces trunk` leaves
  blocked VLANs out of its last list.

### Changed
- `netlab tui` has its own colours, taken from the logo. Only the panel you work in has a bright
  frame; green, yellow and red are kept for results and cables.
- In a lab, the objectives come first in the side panel. The list of the network is shown only
  while the map is hidden or does not fit.

### Fixed
- The objectives of `ccna-vlan-001`, `ccna-trunk-001`, `ccna-trunk-002` and `ccna-exam-001` name
  every address, gateway, VLAN name and port they grade. Before, some were only in the hints.
- Hints no longer blame the cable that a check pulls out when another way should have worked, or ask for
  `root primary` where it is refused.
- Hints no longer ask for OSPF on a line where neither side uses it, such as the one to a
  provider. They name a default route that is not passed on instead.

## [0.4.0] - 2026-12-16

OSPF, NAT and three new labs, one of them an exam. Progress saved with 0.3.0 still opens.

### Added
- Address translation: `ip nat inside` and `outside`, `ip nat inside source` with `static`
  or `list` and a pool or interface, `overload`, `show ip nat translations`,
  `show ip nat statistics` and `clear ip nat translation *`. `ping`, `telnet`, access
  lists, hints and grading see the translated addresses.
- A lab on NAT, `ccna-nat-001`, and `nat_source` and `nat_published` requirements for lab
  authors.
- OSPF in a single area: `router ospf` with `network`, `router-id`,
  `passive-interface` and `default-information originate`, `ip ospf cost`, and
  `show ip ospf neighbor`, `show ip ospf interface brief` and `show ip protocols`.
  Learned routes appear in `show ip route`, and `ping`, hints and grading follow them.
  Access lists can match `ospf`.
- A lab on OSPF with a backup line, `ccna-ospf-001`, and `ospf_neighbor`, `ospf_route`
  and `ospf_passive` requirements for lab authors.
- An exam lab, `ccna-exam-001`: one company network from scratch, with VLANs, a trunk,
  routing, DHCP and access lists.
- F4 in `netlab tui` shows the objectives in the console, for when the side panel is
  hidden or too short.

## [0.3.0] - 2026-12-15

Access lists, DHCP and three new labs. Progress saved with 0.2.0 still opens.

### Added
- A troubleshooting lab with four DHCP and access list faults, `ccna-tshoot-004`.
  Labs can start with any IOS configuration, using `configuration` in
  `initial_state`.
- DHCP: routers hand out addresses with `ip dhcp pool` and
  `ip dhcp excluded-address`, and pass requests on with `ip helper-address`. PCs
  and servers ask with `ip address dhcp`; `ipconfig` and `show ip dhcp binding`
  show the result.
- A lab on DHCP, `ccna-dhcp-001`, and a `dhcp_client` requirement for lab authors.
- Access lists on routers: standard and extended, numbered and named, with
  `ip access-group` and `show access-lists`. `ping` and grading follow them.
- `telnet <address> [<port>]` on every device tests whether a TCP port answers.
- A lab on access lists, `ccna-acl-001`, and an `access_policy` requirement for lab
  authors.

### Changed
- The README and guides are rewritten, with a screenshot and a list of labs. Early
  design documents moved to `docs/history`.

## [0.2.0] - 2026-12-15

The first tagged release.

### Added
- A troubleshooting lab on static routes with three routers and three faults,
  `ccna-tshoot-003`. Labs can start with routes configured, using `routes` in
  `initial_state`.
- `netlab progress` shows the first, best and last score of each lab and the topics
  to review; `netlab progress <lab>` lists every submit. Submits are remembered from
  now on, on this computer only, and survive `netlab reset`.
- Static routes on routers: `ip route` and `no ip route`, including default and
  backup routes, and `show ip route`. `ping` and the `connectivity` check follow
  them.
- A two-router lab, `ccna-route-001`, and a `static_route` requirement for lab
  authors.
- GitHub Actions runs the linter, the tests and a package install check on every
  push and pull request.
- Two troubleshooting labs, `ccna-tshoot-001` (one fault) and `ccna-tshoot-002`
  (three). `netlab list --difficulty` accepts `troubleshooting` and `exam`.
- Labs can start with router subinterfaces already configured, using
  `encapsulation` in `initial_state`.
- `netlab tui <lab>` opens a lab full screen, with the network, the objectives and
  the console together. F1-F6 give help, switch device, submit and show hints, and
  the last submitted score stays on screen. It shares saved sessions with `start`
  and `resume`. Adds the `textual` dependency.
- Framed screens in terminals at least 80 columns wide: `netlab list` is a table
  with saved scores, starting a lab shows its network and objectives, and the
  assessment shows score bars and what to fix. The prompt is coloured. Piped
  output and narrow windows keep the plain text.
- Labs can grade reachability with a `connectivity` requirement ("PC-A must reach
  PC-B"). `--hints` names what is blocking the traffic.
- `ping <address>` on every device. The result follows from the configuration:
  VLANs, trunks, subinterfaces and default gateways, in both directions.
- Sessions remember the lab version they were started on; `resume`, `assess` and
  `status` warn when the lab has changed since.
- The assessment report shows what was expected and what was found for every lost
  point. `submit --hints` and `netlab assess --hints` also show how to fix it.
- `show interfaces [<interface>]` reports state, description, address and 802.1Q tag.
- Labs are included in the installed package, so `netlab` works from any folder.
  A `scenarios/` folder in the current directory still takes precedence.
- `do` runs `show`, `copy`, `assess` and `submit` from configuration modes.
- `no vlan <id>` and the `no switchport ...` forms undo VLAN and port settings.
- `connect <device>` moves a running session to another device of the lab from
  any mode; each device keeps its own mode. `connect` alone lists the devices,
  and `netlab resume` returns to the last one used.
- Session persistence milestone completed (roadmap item 8):
  - **Auto-save on session exit**: every termination path — `exit` at the `>`
    prompt, `Ctrl-C`/`Ctrl-D` on an empty line, pipe EOF — writes the session's
    *final* `NetworkState` to disk before the farewell renders; a failed save
    surfaces as an error and suppresses the farewell, so "progress saved" is
    never claimed unless it is true.
  - Session-start hints now state exactly how to terminate (`Quit:` line) and
    that quitting saves (`Save:` line); the farewell confirms
    `Session ended — progress saved.` plus the `netlab resume <id>` hint.
  - `netlab status [scenario-id]` — index of saved sessions (device, save
    time, scenario title; unreadable files flagged, exit 1) or one session
    detailed with device, save time, the score its saved state earns now,
    and resume/assess/reset next-step hints.
  - `netlab.persistence.list_sessions()` — readable snapshots newest-first
    plus per-file problems (corrupt JSON, validation or schema-version
    mismatch) instead of failing the whole listing.
  - Test-suite guard: `tests/conftest.py` points `NETLAB_SESSIONS_DIR` at a
    per-test temp directory so no test can touch the real sessions store.
- Argenta-inspired terminal presentation layer (`netlab.cli.ui`):
  - One printer (rich `Console`, stdout/stderr split) and one message
    vocabulary — `info`/`success`/`warning`/`error` (single `Error: ` prefix)
    / `hint` — replacing scattered `typer.echo`/`typer.secho` calls; the
    `rich` dependency is now actually used for CLI output.
  - Dividing lines: static full-width `─` rules (capped at 80 columns) for
    section headers and `netlab list` entry separators, and content-fitted
    dynamic rules framing session banners.
  - `start`/`console`/`resume` open with a framed welcome banner (title,
    device, difficulty, objectives) plus a startup tip, and close with a
    farewell (`Session ended.` + the `netlab resume <id>` hint) on every exit
    path — the persistence-facing hand-off for the next milestone.
  - `netlab list` entries gained a section header, difficulty tag colours,
    column-aligned `devices:`/`estimated:` labels, and dividers between
    entries; `netlab devices` gained a difficulty line and a `Devices`
    section header.
  - Output contract: markup parsing and auto-highlight disabled (verbatim
    lines), no library re-wrapping, no ANSI escapes when piped, colours on a
    TTY with `NO_COLOR` honoured — pinned by `tests/unit/test_cli_ui.py`.
- ASCII topology diagrams (`netlab.diagram`):
  - `render_diagram(topology)` draws device boxes in declaration order, one
    cable row per link dropped from each endpoint's box centre, exact
    junction glyphs (turns `└ ┘`, shared drops `├ ┤`, crossings `┼`), and a
    cabling legend for every `HOST:Interface` pair. Deterministic,
    dependency-free, no trailing whitespace.
  - `netlab list` renders the diagram under every scenario by default
    (`--no-diagram` for the compact list); `netlab devices` shows it under
    `Topology:`.
  - Tests: golden two-device rendering, no-links/unknown-endpoint edge
    cases, crossing and shared-drop glyph checks, every shipped scenario —
    378 total.
- Console rendering & command-buffer traversal milestone:
  - Inline terminal-stream rendering: prompts are written inline at column 0
    and stay anchored there — repeated commands can no longer accumulate
    horizontal offset (root cause: full `tty.setraw` disabled `OPOST`/`ONLCR`,
    so `\n` stopped returning the carriage; the console now runs raw *input*
    with cooked *output*).
  - `netlab start`/`netlab console` use a verbatim console writer; `typer.echo`
    no longer double-spaces prompts.
  - Prompt-aware, wrap-aware line editor: whole-line redraws anchored at the
    prompt, prompt-width continuation indent for long input (readline style),
    stale-row cleanup on edit/recall, resize-safe width handling.
  - Session command buffer with `↑`/`↓` traversal (never executes), prefix
    (similar-command) recall, draft restore past the newest entry, editing
    without mutating history, bounded in-memory size (100, matching the
    analytics history), session-scoped isolation, nothing persisted to disk.
  - `Ctrl-C` aborts a non-empty line IOS-style (`^C`) without executing it;
    `Ctrl-C`/`Ctrl-D` on an empty line end the session like EOF.
  - Tests: 37 editor tests against a terminal emulator (layout, wrap, resize,
    traversal, prefix recall, key semantics) and 6 real-pty end-to-end tests
    (CRLF/OPOST regression, column-0 anchoring after output, recall + execute,
    traversal-without-execution, Ctrl-C/Ctrl-D) — 323 total.
- Deterministic grading engine (`netlab.grading`, milestone 6):
  - `grade(scenario, state)` → frozen `Assessment` (results in scenario order,
    per-category rollup, percentage, summary) — no LLM, no rendered text, no
    timestamps; identical state always grades identically.
  - One deterministic validator per requirement type (10 types), resolved via a
    type→validator registry; unknown types raise `GradingError`.
  - Explicit partial credit (doc §24): half-configured trunk, access VLAN
    without the mode command, unpruned trunk allowed-list, right subnet with
    wrong host address, shutdown interface — each a fixed fraction chosen by
    the check, never invented at runtime. Default state values never earn
    points (an unconfigured lab scores exactly 0).
  - Terminal report renderer consuming the structured assessment
    (`render_assessment`); calculates nothing, no width assumptions.
  - `assess` / `submit` session commands (privileged EXEC) render the report.
  - Golden-configuration gate: doc §74 router-on-a-stick golden config through
    the real CLI engine scores 100/100; 13 negative mutations each fail exactly
    the expected requirements; determinism, state-immutability, and
    integration tests (`tests/scenarios/`, `tests/integration/`).
- Engineering audit (`docs/milestone-1-5-audit.md`) with measured baseline
  (tests, lint, CLI smoke run, performance), defect list D1–D8, milestone
  status table, and explicit deferred items.
- uv project scaffolding (`pyproject.toml`, dev dependency group, `netlab` console script).
- Phase 0 architecture review (`docs/architecture-review.md`).
- Domain model in `netlab.core` and `netlab.devices`:
  - IOS configuration modes (`ConfigMode`), device types, switchport modes, VLAN/link status enums.
  - `Command` model (raw/verb/arguments/mode) for the future CLI parser.
  - Error taxonomy (`NetLabError`, command errors, domain errors).
- Device layer: `Interface` (canonical IOS names, switchport state, IPv4 addressing, subinterfaces),
  `VLAN`, `Device` base with running/startup configuration snapshot (`Config`), `Switch` (VLAN
  database), `Router`, `Host` (PC/Server with default gateway).
- Network layer: `Endpoint`, `Link`, validated `Topology`, and the authoritative `NetworkState`
  aggregate.
- Scenario layer (`netlab.scenarios`):
  - Pydantic schema with 10 discriminated requirement types, fail-early validation, and
    points-must-sum-to-total enforcement.
  - YAML loader with file-context diagnostics; `discover_scenarios` tolerates broken files.
  - `build_initial_state` instantiates the topology and applies pre-configuration
    (VLANs, interface state, host gateways) for troubleshooting-style labs.
  - `validate_requirements` checks that grading rules reference real devices/interfaces.
- First milestone scenario `scenarios/vlan/ccna-vlan-001.yaml` (router-on-a-stick; 15 requirements
  across 5 categories summing to 100 points).
- IOS CLI engine (`netlab.ios`):
  - Five-mode state machine (`CliSession`) with context-aware prompts and full
    `exit`/`end`/`enable`/`disable` transitions.
  - IOS-style parser: per-word unique-prefix matching (`conf t`), case-insensitivity,
    ambiguity (`e` in EXEC → `% Ambiguous command.`), incomplete-command detection for
    truncated input, and caret-positioned `% Invalid input detected at '^' marker.` errors.
  - Structural commands: `hostname`, `interface` (with IOS-like creation of missing
    interfaces/subinterfaces), `vlan`, `name`, `help`/`?`; device gating registers VLAN
    commands only on switches.
  - Command history entries recorded per execution for later analytics (doc §34).
- `netlab console --scenario <id> --device <host>` interactive device session.
- Verification layer (stage 5) — show commands rendered from authoritative state:
  - `show vlan brief` (ports grouped per VLAN, trunks under native VLAN),
    `show interfaces trunk` (mode/encapsulation/status, allowed-and-active VLANs),
    `show ip interface brief` (addressing + derived up/down state),
    `show running-config` / `show startup-config` (IOS-style configuration language).
  - `copy running-config startup-config` snapshots state; startup output is rendered
    from the frozen snapshot with the same renderer, and later mutations cannot
    affect it (isolation tests).
- Configuration commands (stage 4) mutating the authoritative network state:
  - `switchport mode access|trunk`, `switchport access vlan` (auto-creates missing
    VLANs per decision B6; assigning the VLAN does not imply the mode), trunk
    `allowed vlan` with IOS `all`/`add`/`remove`/`except` verbs, `trunk native vlan`.
  - `ip address A.B.C.D M.M.M.M` (dot-mask or `/prefix`), `no ip address`,
    `encapsulation dot1q <vlan>` on subinterfaces only.
  - `description` (free text), `shutdown`/`no shutdown`.
  - End-host surface per decision B9: `ip address`, `no ip address`,
    `ip default-gateway` on PCs/servers (both EXEC modes, Packet Tracer style).
  - Parser upgraded for multi-token arguments, free-text arguments, and
    variable-length VLAN-list arguments with caret-positioned errors.
  - Golden-configuration smoke test: the entire milestone lab executes through
    the CLI engine with zero error output.
- Atomic `Interface.set_ip` / `Interface.clear_ip` operations for paired IPv4 state.
- Minimal `netlab` CLI entry point (`netlab version`), `netlab list` / `netlab devices` /
  `netlab start` / `netlab console`.
- Unit tests for the domain model and CLI entry point.

### Changed
- `ccna-vlan-001` (now version 3) gives 10 points for PC-A reaching PC-B. They come
  from the two access port checks, now worth 5 points each.
- Labs that grade missing devices or ports, use the wrong kind of device, or have
  an initial state that cannot be applied are refused when they load. `start`
  only warned about some of these.
- Correct addresses, access VLANs and port modes earn half when their interface
  is down for any reason; only a shut interface with an address counted before.
- `ccna-vlan-001` (version 2) also grades PC-B's default gateway. Host Addressing
  is still worth 15 points.
- `netlab start` / `netlab console` refuse to run over saved progress and point
  at `netlab resume`; `--fresh` starts over deliberately.
- Progress is saved after every accepted command, not only on exit, and session
  files are replaced atomically.
- `Device.node_id` is the fixed lab identity; `hostname` is configuration only.
- `netlab save` no longer rebuilds-and-overwrites: it creates a session from
  the scenario's initial state only when none exists, and reports (without
  touching the file) when progress is already saved — interactive sessions
  keep their live state up to date automatically.
- Domain failures are routed through one system error handler (`_guard` →
  `ui.fail`) instead of per-command `except … secho … Exit` boilerplate;
  `PersistenceError` is a `NetLabError`, so the duplicated persistence catch
  clauses are gone.

### Fixed
- Loopback and VLAN interfaces always showed as down, and VLAN interfaces were
  listed as ports in `show vlan brief`.
- "Correct subnet" credit and mask hints assumed every network was a /24.
- A wrong address on a shut interface earned half credit.
- Shutting down a port left the other end of the link showing up.
- `ip address` accepted wildcard masks (`0.0.0.255` became /24) and addresses no
  interface can use, such as the network address. The error now says why.
- `interface gi 0/1` (with a space) was rejected.
- `switchport trunk encapsulation` was rejected before `switchport mode trunk`,
  the order Catalyst switches require. It is now accepted in either order, kept
  when the port leaves trunk mode, and listed first in `show running-config`.
- `interface`, `vlan` and `hostname` were rejected inside interface and VLAN
  configuration, and `!` lines were errors, so a pasted configuration failed.
- Starting a lab that had saved progress overwrote it on exit.
- Two terminals on the same lab overwrote each other's work; the second is now
  refused.
- Renaming a device (`hostname`) made the saved session impossible to load and
  broke `show` output that depends on links. Saves already affected load again.
- A rejected command could still change state, leaving a session that saved but
  never loaded. Commands now apply completely or not at all.
- `switchport mode access` failed on a trunk with an explicit encapsulation.
- `netlab reset --all` ignored `--scenarios-dir` and deleted sessions whose
  scenario it could not find; they are now kept and reported.
- `netlab save` could only ever snapshot the scenario's *initial* state (it
  rebuilds from YAML in a separate process), so student progress could never
  reach disk; sessions now auto-save on exit, and `netlab save` refuses to
  clobber an existing session file.
- Soft `netlab reset` re-saved the session under the scenario's first
  topology device (`SW1` → `R1`), silently moving the student off the device
  they had been working on; the recorded hostname is now preserved (first
  device is only a fallback for saves that name an invalid device).
- Unknown scenario ids (and other lookup failures) in `netlab devices` /
  `start` / `console` / `save` / `resume` / `reset` / `assess` printed a raw
  Python traceback; they now render as one clean `Error: …` line (exit 1).
- `show vlan brief` / `show interfaces trunk` on a non-switch rendered a
  bespoke `% Invalid input detected at '<cmd>' on <host>` string that
  contradicted the command reference; both now raise the shared command error
  and render the canonical `% Invalid input detected at '^' marker.` + caret.
- Bare `show` rendered an invalid-input marker although the input is merely
  incomplete; it now renders `% Incomplete command.` as documented.
- Console loop now terminates at pipe EOF instead of re-prompting forever, and
  `run_console` propagates `SessionExit` (documented contract) — regression-tested.
- Removed left-over debug prints and a dead output buffer from the session.
- Restored IOS-style `% Ambiguous command.` for bare `e` in EXEC modes; duplicate
  command registration is now rejected at registration time instead of being
  deduplicated at resolve time.
- Command history is bounded (`HISTORY_BUFFER_SIZE`, deque-backed).
- `show ip interface brief` sizes the interface column from the widest short name,
  so long interface names cannot shift the remaining columns.

[Unreleased]: https://github.com/kiamamartin/netlab-cli/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/kiamamartin/netlab-cli/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/kiamamartin/netlab-cli/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/kiamamartin/netlab-cli/releases/tag/v0.2.0
