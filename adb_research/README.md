# ATM7039S Research Toolkit

Part 1 supports offline evidence review and an owner-operated, physically unqualified USB profile for the original RG35XX running standard Koriki Linux 3.10.37 build #75. The Windows launcher and core toolkit use Python 3.11+ and the standard library. An existing platform-tools ADB 1.0.41 or newer is required only for device operations. The launcher installs nothing and requires no elevation.

## Operator guide

1. Extract or clone this branch, keeping the whole repository together. On Windows, open **ATM7039S-Research.cmd** for the menu. Use the offline options first. **Import V3** with a blank path uses the checked-in OBS-001 summary. **Analyze shutdown evidence** compares known cases without connecting to anything.
2. Choose **Import log** for a saved Koriki log or **Import V3** for another supported JSON summary. A V3 archive should first be processed by the repository's existing runtime capture tool. Treat saved recorder output as its own evidence kind. The toolkit writes a versioned host capture even for offline imports.
3. Use **Inspect** to review results, **Compare** for two captures and **Export** for a public manifest and summary. The default output directory is `ATM7039S-Research/captures` under the user's home directory. Each invocation prints the exact destination. Keep unrelated raw logs and original media private.
4. Only after a separate owner review, follow the [first physical validation plan](physical-validation.md). The live menu requires the owner confirmation phrase. The executable is found in the current directory, beside the checkout, in the Android SDK's platform-tools folder, or on PATH. Supply the exact trusted ADB path if detection fails. Leave other ADB devices disconnected. The tool checks USB selection and the expected firmware signals without relying on the gadget's product name.
5. The screen shows the current step, measurement ID, elapsed time and counts of complete, skipped and failed items. Use Ctrl+C to stop. Review an unfinished manifest before any new session. If the tool reports remote state uncertain, remote termination has not been established. End collection and review with the owner. There is no automatic retry.

Scriptable equivalents from the repository directory:

```powershell
python -m adb_research --json capabilities
python -m adb_research --output C:\Research\ATM7039S import-v3
python -m adb_research --output C:\Research\ATM7039S import-log "C:\Research\koriki-dmesg.txt"
python -m adb_research --json inspect "C:\Research\ATM7039S\SESSION"
python -m adb_research validate "C:\Research\ATM7039S\SESSION"
python -m adb_research --json compare "C:\Research\ATM7039S\SESSION-A" "C:\Research\ATM7039S\SESSION-B"
python -m adb_research --json shutdown
python -m adb_research --json shutdown --decoded-part6 "C:\Research\redacted-export.json"
python -m adb_research export "C:\Research\ATM7039S\SESSION" "C:\Research\Exports"
```

Owner-only commands are documented separately. Success returns 0 and a denied, failed or partial capture returns 2. The CLI reports Windows input or filesystem failures without printing raw bytes or private device identifiers. No connected handheld is required for any command above.

## Architecture and safety

- **Policy.** [policy.py](policy.py) is the only device-command registry. Observation manifests, imported logs, research catalogues and model output provide data only. Immutable profile and probe definitions bind S0 classification, fixed command, source rationale, size budget and time budget. No arbitrary profile, path or shell options are accepted.
- **Transport.** [transport.py](transport.py) requires a single online candidate, matches USB-only selection to the advertised transport ID, and checks again before and after collection. It matches UTS identity and exact device-tree strings and records existing UID 0. After initial identification it uses a private, syntactically validated boot UUID as a same-command lease guard. A read may generate the kernel's boot UUID if it has not already been materialized. It is used only in memory and is omitted from audit and export. Release binary hashes and PCB markings remain unverified. An owner must independently exclude incompatible firmware.
- **Bounds.** A host account lock serializes toolkit USB sessions. The broker runs one ADB client at a time with bounded pipe drains, five- or ten-second local deadlines, 8–256 KiB byte limits, a maximum of 12 planned measurements beyond identity and a 180-second session. There is no polling or retry. Completion uses a fixed terminal status marker to handle legacy exit propagation. If the client is killed, its eventual remote state remains unknown. A pre-dispatch lease recheck reduces the risk of transport replacement. The host ADB server remains a trusted shared component.
- **Evidence.** [parsers.py](parsers.py) reuses selected V3 primitives with suitability and privacy checks. [evidence.py](evidence.py) stores only typed allowed fields in an incrementally replaced manifest. A unique folder, typed metadata, command audit, timestamps, per-item hashes, manifest hash and completion state support integrity checking after interruption. Raw data, serials, USB paths, unbounded stderr and the boot guard are never persisted by the toolkit. V3 attribution and formal observation approval stay separate. [offline.py](offline.py) compares like profile and measurement semantics, limits windows and clearly reports missing data. [shutdown.py](shutdown.py) imports selected fields from the existing PR #12 decoder instead of depending on the experimental branch.
- **Trust boundary.** The launcher runs as the owner with a trusted ADB executable. The broker guards its own operations. It cannot prevent an agent with terminal/USB permissions or another process using the same ADB server from independently bypassing it. No local IPC or network service is exposed. Future agent support must use bounded typed requests, OS accounts/ACLs or a separate runner, USB ownership controls and owner-scoped approvals.

The first release has one executable profile and offline boundaries for GarlicOS, Anbernic stock, bare metal, Linux 6.12 and OpenOyster. Only the Koriki build/profile has parsers bound to device paths. Firmware labels on the same board cannot opt themselves into that profile. An offline adapter or explicit absence is preferable to assuming equivalent interfaces.

The remote shell runs existing device utilities. Utility and shell execution can affect normal software bookkeeping and access metadata on production mounts. The toolkit avoids ordinary on-device file reads, uploads and output files. Its software-only profile does not attest byte-for-byte target filesystem immutability.

## Measurement admission

The [ADB measurement safety register](safety-register.md) centralizes excluded interfaces, known related-source side effects, uncertain hazards, privacy restrictions and the evidence required for individual qualification. It is documentation only; it does not expand the executable registry or physical approval scope.

| ID | Part 1 disposition and access basis |
| --- | --- |
| ID-01 | UTS and current effective UID, plus kernel-generated private boot UUID for continuity. Gated by owner approval and USB proof. |
| ID-02 | Two exact live OF properties shown in OBS-001 and the prior survey. Decoded from hex and exact-match checked. |
| ID-03 | Kernel-stored boot arguments with fixed token projection. |
| CPU-01 | SMP CPU metadata, three masks and fixed existence probes for CPU0/CPU1 DT nodes. |
| CPU-02 | Kernel policy min/max/governor fields. Driver-backed rate getter excluded. |
| MEM-01 / MEM-02 | Selected kernel memory counters, OF bytes and System RAM resource entries. Different measurement keys and units. |
| LOG-01 | Existing ring snapshot via plain non-clearing dmesg. Known typed messages only. No follow or clear. |
| STO-01 | Proc partitions and mounts, fixed MMC link and stored SD/MMC type. No card identifiers, arbitrary mount paths or device nodes. |
| FB-01 | Fixed framebuffer 0/1 geometry and bit depth from cached fields. No framebuffer device opens. |
| DEV-01 | Exact classes or bounded pattern listing and existence only. No descendant attribute content or driver-specific getters. |
| USB-01 | Host selection metadata, with USB state from pre-existing logs represented by LOG-01. No additional device command. |

The Phase 0 design catalogue proposed 35 IDs. Part 1 has 11 fixed device probes including the two identification probes, plus one host-only item. All others remain unqualified, deferred or prohibited from live execution. The related vendor thermal getter starts conversions and can clear pending status. The battery gauge test attribute mutates a shared FIFO, and cached battery properties can wait and update state. No PMIC/battery/thermal telemetry, event-node access, clock rates or register operations are available. [Device capture baseline](../device/README.md) · [V3 capture paths](../device/capture.sh) · [Vendor thermal implementation](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/thermal/owl_thermal.c#L455-L534)

Propose a measurement with its ID, research question and exact runtime path. Resolve the producing callback, data source, hardware and lock/timeout behavior, target release, privacy and interpretation. Add parser fixtures and a fail-closed admission rule before requesting separate physical qualification. Ensure the initial profile remains S0. Catalogue and release changes never grant authority without a reviewed code change. A successfully returned value establishes an observation, not driver functionality or a safe sampling frequency.

## Developer verification and extension

Run `python -X utf8 -m unittest tests.test_adb_research -v`. The simulator negotiates the fixed host and remote paths and never invokes ADB. The subprocess limit test launches only Python. Built-in replay uses OBS-001 with an independently typed projection. Simulated evidence and host-derived imports are identified in manifests. Use the repository's existing validation workflow for applicable cross-project checks. This change does not rewrite the existing observation schema, V3 captures, firmware analyses, or PR #12.

An added parser should project only known fields into an explicit public schema. Confirm bounded malformed inputs, redaction of stderr or private values, comparison semantics, and equivalence before enabling the profile. Keep stable IDs and add a versioned adapter when meanings differ. The focused [shutdown report](shutdown-report.md) and [coverage and roadmap](coverage.md) account for dependencies and remaining limits.
