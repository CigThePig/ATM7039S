# ATM7039S runtime research

This procedure uses Windows PowerShell and ordinary Android Debug Bridge (ADB) to study the original 2022–2023 ATM7039S RG35XX. The initial reference is standard Koriki v1.0 with Linux 3.10.37 #75 on the owner's spare TF1 card. Start with a research question, check existing evidence, review the exact measurements, collect raw output and compare against established observations. A local Codex session can operate the host terminal with the owner's explicit authorization. Other releases require their own provider and safety review.

- [First Codex session prompt](physical-validation.md) for the bounded identity and baseline experiment.
- [Measurement registry](measurements.md) for exact paths, limits and evidence grades, and the [safety register](safety-register.md) for restrictions and qualification.
- [Independent research summary](RESEARCH-SUMMARY.md), [technical audit](measurement-safety-research.md), [measurement candidates](measurement-register.md) and [staged qualification roadmap](measurement-qualification-plan.md). Use the first-session procedure for the exact proposed scope.
- [Hardware roadmap](coverage.md) and [shutdown dossier](shutdown-report.md) for research priorities.
- [TF1 / SD2 read-only test design](tf1-sd2-read-only.md).
- [Computational research guide and D-pad worked example](computational/README.md).
- [December 4 direct ADB record](physical-validation-record.md), [Koriki #75 hardware characterization](koriki-75-characterization.md), and [measurement qualification findings](measurement-qualification-findings.md).

## Historical evidence

The [Part 1 survey record](https://github.com/CigThePig/ATM7039S/blob/9cb05a3985bdf0c196a02ee791f97b4f917a10b0/adb_research/coverage.md) and [owner's discussion record](https://github.com/CigThePig/ATM7039S/pull/13#issuecomment-7397209624) record successful ordinary PowerShell/ADB access and useful output from Koriki #75, including existing UID 0 according to the survey. No exact successful PowerShell transcript was found in the tracked files, relevant PR discussions or PR #13's original CI artifact inventory. The commands below are reviewed candidates or match operations in the V3 script. The [V3 fallback ADB route](../../device/README.md#adb-route-fallback-only-separate-approval) documents a separate kernel-swap and script procedure. [OBS-001](../../reports/v3-first-hardware-capture.md) is the physical V3 reference for comparable values, with its own procedure and capture provenance.

| Record | Result and limits |
| --- | --- |
| Part 1 offline verification | [CI at 9cb05a3](https://github.com/CigThePig/ATM7039S/actions/runs/47089370361) passed. The transport test used a simulator. |
| Identify attempt 1, 9cb05a3 | Owner-supplied Codex report from a clean checkout. Host discovery and USB selection succeeded. ID-01 ended with `remote-state-uncertain / remote-exit-unavailable`. Exit 2, partial capture, ID-02 skipped, no Quick capture and no verified device or firmware identity. Integrity checking reportedly passed and OBS-001 comparison found missing values. The original manifest and diagnostics are unavailable. |
| Identify attempt 2, session `c1155df9a04f492da0943246e97a0aba` | Owner-pasted manifest reports 0.1.1 and 9cb05a3. All 12 listed host checks succeeded, although the recorded ADB version is null. ID-01 used `legacy-pty` and ended with `remote-state-uncertain / unexpected-framing`. ID-02 was skipped. The session was partial, with no measurement data or verified identity. Local source changes are unknown. Power and USB conditions are unknown in the manifest. |

Neither attempt establishes exact shell bytes, remote completion, an ADB-induced hardware fault or a comparable hardware result. The second manifest is reproduced in the discussion. Its original file, hashes and diagnostic streams were unavailable for independent verification. The former PR description's offline statement refers to initial implementation testing. Historical code, simulated tests and typed projection are preserved at [the Part 1 revision](https://github.com/CigThePig/ATM7039S/tree/9cb05a3985bdf0c196a02ee791f97b4f917a10b0/adb_research). The later direct sessions are documented separately in the [December 4 record](physical-validation-record.md).

## Windows procedure

1. Read the relevant evidence and review one bounded plan. Name the target board, firmware, exact operations, expected output, limits, dependencies and conditions for stopping. Obtain explicit owner approval for the session and approved command list. Keep a single USB candidate and one command in flight. Close other tools that might operate ADB. The owner connects the already-working spare-card Koriki system and observes the handheld.
2. Locate the existing trusted `adb.exe` with `Get-Command adb.exe -CommandType Application` or inspect the existing Android SDK `platform-tools` directory or the path used by the owner. Use its absolute path. If absent, use Google's [SDK Platform Tools for Windows](https://developer.android.com/tools/releases/platform-tools) and record the executable source/version. Installation is host-side.
3. Use `adb.exe version`, then `adb.exe devices -l`. These are standard host commands. Record their actual outputs privately. Require one connected, online USB target in state `device`, confirmed by the discovery output and the owner's physical setup. Keep the serial private and explicitly select it with `-s`. Stop on ambiguity, a network target, `offline`, `unauthorized`, target changes or disconnect. Use initial discovery for identity, and recheck the selector before the baseline phase and after collection, with no new device action after a stop condition. [Android ADB command documentation](https://developer.android.com/tools/adb).
4. Execute the reviewed one-shot commands with a host deadline and separate output streams. The ordinary PowerShell spelling is `& $adb -s $serial shell uname -r` (ID-01 candidate, historical exact invocation unavailable). Use the capture procedure below for evidence. When an exact path needs remote quoting, review the actual argument line and shell interpretation first. Scope all target commands to that serial. Leave legacy shell negotiation to ADB. Require no custom completion marker, PTY mode or shell-v2-specific feature.
5. Check ID-01 and ID-02 against [the registry](measurements.md). Distinguish board provenance supplied by the owner, observed kernel/DT identity, and independently established release provenance. Matching strings support **Koriki #75 profile consistency**. An exact release requires separate provenance evidence such as catalogued boot-file hashes from contemporaneous or already recorded offline evidence. Report missing provenance as unknown. UID 0 establishes an already-root shell. End the session if identity or root prerequisites fail.
6. Have the owner observe and record the idle menu, display and apparent stability before and after each phase, while keeping cable, host port and load stable. This control requires no extra target calls. Record external-power and charging context only as independently observed or unknown. Collect approved baseline items one at a time. End on timeout, over-limit output, unexpected stderr or stdout, command errors, target change, unstable device behavior or uncertain execution. Keep the evidence so far and mark remaining items skipped. Do not automatically retry or switch transport. If a one-shot command returned promptly with complete expected content but the remote exit status is unavailable, record the observation and remote status separately. Any doubt that the command finished or that output belongs to the requested command is a stop condition.

### Later measurements

Use the exact registry path and separately reviewed scope. Registration discovery examines names or path existence without opening attributes or following entry symlinks. In particular, exclude power-supply `uevent` and runtime PM accounting files. For CPU-02 use only stored policy fields. A later LOG-01 proposal requires the attributed, argument-free BusyBox `/bin/dmesg` snapshot. Parser and optical-decoder examples below operate on saved host evidence. [Measurement registry](measurements.md) · [qualification plan](measurement-qualification-plan.md)

### Host deadlines and raw output

For USB-01 on this Windows host, plan 15 s for the initial cold `devices -l` call. An approved plan may name a higher initial bound up to 30 s. Keep the 5 s deadlines for `version` and selector rechecks and use the registry limits for all other commands. A startup notice followed by a client timeout documents host discovery failure before target shell dispatch. The retained host log may explain a late startup ACK on a closed pipe without another device command. Record the server state as unknown if the host record does not establish it.

On Windows, PowerShell `Start-Process` can launch the native executable with stdout and stderr redirected straight to separate local files. Use fresh paths outside the checkout. Redirect stdin from an empty, host-local file to prevent an interactive session. Use `-PassThru` to check the **client** process. Avoid PowerShell text pipelines for raw capture. On older ADB shells, target stderr can be merged into client stdout, regardless of separate host files. [PowerShell process documentation](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.management/start-process).

For example, after the host has selected the single approved USB serial, use this form for the approved **ID-01 candidate** `uname -r`. The variables name the trusted executable, exact serial and three distinct absolute host paths. Review the serial as a single USB identifier before constructing the literal argument line. This recipe is for those simple fixed arguments and does not take arbitrary shell input.

```powershell
$arguments = "-s $serial shell uname -r"
$client = Start-Process -FilePath $adb -ArgumentList $arguments -NoNewWindow -PassThru `
    -RedirectStandardInput $emptyFile -RedirectStandardOutput $stdout -RedirectStandardError $stderr
```

Enforce the registry deadline from dispatch. Use a host stopwatch and short bounded `WaitForExit(milliseconds)` intervals so file sizes can be checked while the process runs. At each interval check the sum of stdout/stderr lengths and check it again at exit. A periodically observed size limit is a stop threshold, with possible brief overshoot. Use the conservative size expectations in the registry and retain bytes already written. Use the first-session phase and aggregate budgets as well as each command limit. On deadline or overrun, stop only the just-launched client if it is still running, with a bounded wait. Record host kill outcome and any bytes captured. Never terminate the shared ADB server. An interrupted or failed client can leave remote completion uncertain.

Record host exit status immediately if the client exits normally, or the intervention separately if it was stopped. Record remote completion independently:

| Remote completion | Evidence to record |
| --- | --- |
| Status reported | The transport is known to propagate the remote status for this invocation. Record the status and how it was obtained. |
| Output observed, status unavailable | Complete expected output arrived through the selected target and the host client returned normally, with no completion ambiguity beyond the unavailable status. Preserve the output as an observation and leave remote exit status unknown. |
| Uncertain | The attempt timed out, lost its transport, exceeded the output budget, or returned malformed or incomplete data. Stop, preserve the streams and mark the session partial. |
| Host only or skipped | Record the host outcome or reason for skipping. No device execution was requested for that item. |

An empty host stderr file alone cannot establish remote success. Keep transport anomalies and negative device observations distinct.

Normalize CR CR LF and CR LF to LF in a decoded host view before checking line shapes. Preserve and hash the native stdout and stderr bytes. Use the original host/client result, the complete expected content, and the available remote status as separate evidence. A reviewed formatting defect can be reconciled offline from saved complete bytes. Preserve the original disposition and record the correction separately. Stop on genuinely uncertain completion. The target command needs no added framing.

### Evidence record

Use one private host folder per session. A plain-text or Markdown record alongside the native output files is sufficient:

- Session ID, UTC timestamp and time zone, operator, exact checkout revision and dirty status, question, approved scope and checklist.
- Board and firmware witnesses, confidence per claim, ADB executable/version, exact target selector in the private record, cable/host power and USB conditions, card/slot, apps or load and owner-visible behavior. Record unknown conditions explicitly.
- Per command, stable measurement ID plus path or field, exact executable/arguments, time/window, deadlines and byte limit, stdout/stderr files and byte counts, host status, any kill/transport event, remote status with basis, and whether output was complete enough to interpret. Use distinct file paths and retain failures.
- Session outcome (`complete against approved scope` or `partial`), skipped items, observations, comparison, confidence, anomalies and remaining questions. Even a complete session can have unavailable remote exit codes or unverified release provenance. A partial session can contain interpretable earlier items.
- Preserve original bytes and SHA-256 hashes locally. Keep the private capture outside Git. Publish only reviewed fields, with a record of omissions or redactions. Remove serials, USB paths, UUIDs, raw stderr, builder or host identifiers, credentials, unrelated file or log content and personal data. Keep derived copies separate from raw evidence. Follow the [contribution and evidence review policy](../../CONTRIBUTING.md).
- To finish remaining work in a separately reviewed session, recheck identity, stable prerequisites, and owner controls. Link any reused result by source session ID, raw filename, hash, and capture conditions. Keep current and historical comparator timestamps separate, retain partial records, and leave previous commands out of the continuation unless explicitly reviewed as new observations. A continuation is never an automatic retry.

## Offline analysis and comparison

**Use the original parsers.** From the repository root, import the single-input helpers from `tools.runtime_capture` and apply those listed below to decoded copies of successful individual stdout files. Validate expected shape, required fields and units before parsing or comparing. Several helpers are permissive and may return empty or partial values from malformed input. Missing, failed, inaccessible, zero-masked, or truncated fields are unavailable evidence. Compare field by field with [the committed OBS-001 summary](../../evidence/observations/OBS-001.json) and cite the exact item and conditions. Do not compare transport errors as hardware differences.

| Raw input | Existing parser and OBS-001 comparison |
| --- | --- |
| `/proc/cpuinfo`, three CPU masks | `cpuinfo(text)` yields `cpu_parts` and `per_cpu[].processor`. `cpulist(text)` yields `possible`, `present`, `online` lists. Compare with `summary.cpu.cpuinfo` and `summary.cpu`. Report mask consistency for the sampling window. |
| `/proc/cmdline` | `cmdline(text)`; compare `boot_dev`, `console`, `bootdev`, `initrd` and topology policy flags one by one against `summary.cmdline`. Review each public field and omit raw/tokens. |
| `/proc/meminfo`, `/proc/iomem`, selected memory DT bytes | Use `meminfo(text)` and `iomem(text)`; compare `summary.memory.meminfo_kB` and `summary.memory.iomem.system_ram`. Record address masking before interpreting RAM ranges. Decode the DT big-endian cells with `decode_reg(raw, ac, sc)` and compare `summary.device_tree.memory_banks`. Keep KiB accounting, DT extent and reservations distinct. Free memory is workload-dependent. |
| Plain saved `dmesg`, partitions, mounts and fixed MMC link | Use `dmesg(text)`, `partitions(text)` and `mounts(text)`. Compare the decoded fields with `summary.dmesg`, `summary.storage` and the MMC link's controller with `summary.storage_model.boot_controller`. A wrapped kernel ring can lack boot messages. Missing lines, a link name and USB presence have limited evidentiary value. |
| Selected DT model and compatible | Decode the exact `od` bytes in order and use `prop_str(raw)`. Require valid hex, NUL-terminated strings and exact ordered values before accepting. Compare with `summary.device_tree.model` and `compatible`. |
| FB-01 and CPU-02 software metadata | Compare individual fixed values to `summary.display` and `summary.cpu.cpufreq`. Compare only overlapping indices/fields. OBS-001 published dimensions for fb0; virtual geometry is independent of scanout and configured frequency bounds are independent of measured clocks. |

A genuine V3 archive still uses `python tools/runtime_capture.py <V3-folder> <summary.json> --report <summary.md>`. That CLI validates the V3 manifest, per-item hashes and script contract. Direct ADB files have a different collection procedure. Use the shared parsers for those files and preserve their provenance without synthesizing a V3 manifest. The [observation ledger validator](../../tools/validate_observations.py) checks accepted repository observations, while [OBS-001 analysis](../../reports/v3-additional-analysis.md) shows how to interpret the storage and memory outputs. Store reviewed direct ADB findings as research reports with explicit capture provenance. The existing V3 ledger rules still apply to V3 entries.

For optical data, reuse the [diag-2 decoder](../../baremetal/diag/README.md) or the pinned [PR #12 decoder](https://github.com/CigThePig/ATM7039S/blob/5501593fc5f3cd8e7e2793e2ccf7fe4d7ee7c417/baremetal/diag/decode_capture.py) for Part 7 format and CRC checks. A decoded export or a CI-generated test image cannot authenticate physical provenance on its own. The [shutdown dossier](shutdown-report.md) records how to interpret those records.

## Infrastructure review

| Decision | Components and reason |
| --- | --- |
| Retained | V3 capture/archive verification, observation validator, runtime parsers, firmware inventory, canonical register definitions, boot-chain and handoff models, and optical decoder/physical records. The new ADB procedure calls the same parser helpers on individual outputs. |
| Simplified | Part 1 registry, firmware gates, power evidence and comparison semantics are recorded here and in the registry, safety register and shutdown dossier. Raw host files and a session record preserve failed output for later investigation. |
| Replaced with direct commands | Ordinary ADB selection and shell dispatch use the Windows host tools. Explicit targeting, approved fixed paths, bounds and stop rules remain part of the reviewed experiment. |
| Removed | Research launcher, menu, CLI, shell framing and transport broker, boot-ID lease, executable policy, capture projectors/schema/exports and their application-specific tests. The Part 1 manifest and simulator remain readable in Git history. Its offline analyzers duplicated V3 projection or PR #12's native decoder. |
| Deferred | Additional firmware profiles, provider-backed readings, transport troubleshooting beyond ordinary ADB, and any new automation until a concrete research requirement justifies it. |
