# First physical session prompt for Codex

Give the text below to a **local Codex session on the owner's Windows PC** with this repository as its working directory. The owner supplies the original RG35XX with the working Koriki spare card, connects it and observes the device as needed. This first session tests whether the direct connection reproduces useful baseline data. Physical research is separate from the offline PR #13 work.

---

## Task and scope

Operate a single, bounded direct ADB baseline on the original ATM7039S RG35XX using PowerShell and the existing trusted `adb.exe`. Read [the procedure and historical validation record](README.md), [registry](measurements.md), [safety register](safety-register.md), [OBS-001 report](../../reports/v3-first-hardware-capture.md) and [shutdown dossier](shutdown-report.md). Record the checkout revision and any dirty files. Use [OBS-001.json](../../evidence/observations/OBS-001.json) as the comparison source. The two historical toolkit Identify attempts were partial and supply no baseline measurements.

Before ADB discovery, present the plan below with the exact scope, host limits and stop criteria. Proceed only with the owner's explicit approval for this session. Confirm the owner has a working standard Koriki spare TF1 card, other ADB devices are disconnected, and the handheld is stable at the idle menu. Keep the cable, host port and idle workload steady. The owner records display and apparent stability before and after each phase. Record cable and external-power context independently where known. No extra target checks are needed for these observations. When the owner authorizes both stages in that plan, a matching identity gate permits the planned baseline. A change in commands, target, conditions or scope requires a new decision. Ask the owner for physical observations or decisions only. Operate the keyboard and terminal yourself.

### Approved scope to present

1. **USB-01, host setup.** Locate the existing trusted `adb.exe`, capture its version and run `devices -l`. Propose 15 s for the initial cold Windows discovery on this host, with up to 30 s only if the approved plan specifies that bound. Keep 5 s for version and selector rechecks. Confirm a single online USB target and record its selector privately. Use the initial discovery for the identity stage, and recheck immediately before and after the baseline stage. Stop on any discrepancy or connection change. Do not probe over a network or start a second ADB server.
2. **Identity gate.** Run the four ID-01 and two ID-02 commands in the [registry](measurements.md) individually, with explicit `-s`, host deadline, local streams and exit record for each. Verify observed kernel, architecture, DT identity and that `id -u` returned 0. Complete host discovery and the identity gate within a 60-second phase budget. Stop on a mismatch or incomplete identity. Match status is profile consistency. State the owner's firmware declaration and any independent offline release evidence separately. Report unverified release provenance when hashes or equivalent evidence are unavailable.
3. **Baseline.** Run only the four explicit CPU-01 reads (omit optional DT existence probes), MEM-01 and ID-03. Compare the three CPU masks, enumerated CPU indices, CPU part, stable memory accounting and selected boot arguments with OBS-001. Treat free memory and online state as sampled, time-dependent values. This baseline excludes additional candidates such as log collection, power or temperature attributes, and IRQ or timer reads. Use the listed per-command deadlines and byte stop thresholds, a 90-second baseline phase budget, and a 180-second aggregate host budget from first discovery through the final selector check. Include selector rechecks in the aggregate and skip the final recheck after any stop condition.
4. **Closeout.** Keep raw host files private. Use the existing parser helpers in [Offline analysis and comparison](README.md#offline-analysis-and-comparison). Report each approved item with reference value, observed value, result (consistent, different, or unavailable), raw-file pointer and limitations. Record exact device/firmware evidence, ADB version, conditions, host status versus remote status, unexpected events, skipped items and session outcome. Distinguish uncertainty about remote exit metadata from uncertainty that an operation finished. Use a sanitized research summary for review. Run no further device commands during analysis.

### Hard limits

Use individual, noninteractive read-only commands only. Keep one host client in flight. Execute no arbitrary root shell commands, raw register/MMIO or PMIC/I²C reads, device-node opens, changes to the handheld, firmware flashing, target file writes, uploads or alternate boot images. Do not elevate or restart a daemon, reboot, change permissions, change settings or run the V3 device capture script. Treat an unavailable command or unexpected format as a result. Do not try a replacement after a failure.

On an unexpected response, deadline, output overrun, transport loss, device change, apparent hang, unexpected device behavior or doubt about completion, stop and report. Preserve failure streams before interpreting anything. Mark the session partial and leave remaining commands skipped. Stopping an ADB client is a host operation. No automatic retries, alternate transports, resets or follow-up probes.

Review decoded newlines and any explainable host shape-check error offline under the [capture procedure](README.md#host-deadlines-and-raw-output). The [December 4 record](physical-validation-record.md) shows the startup-only partials, the A03 CPU parse correction and the separately approved AB04 follow-on. Continuation across sessions requires fresh identity, controls and approval for the remaining scope. Link prior evidence by session ID, raw filename, hash and conditions.

### Follow-up proposal only

The [qualification roadmap](measurement-qualification-plan.md) lists later research scopes. CPU-02's three stored policy fields belong to Stage B. Frequency getters, registration discovery, power-supply `uevent`, runtime PM accounting, and `dmesg` are outside the first session.

The [original OBS-001 binding evidence](physical-validation-record.md#historical-b3-closeout) closes B3. Reuse it for the normal legacy I²C/PMIC comparator. Any later PR #12-related measurement needs a specific unresolved question, offline attribution first, and a separate plan naming the exact source and build, controls, bounds, evidence, interpretation limits and stop criteria. The observed Linux shutdown failure and any battery-only shutdown experiment belong to PR #12.

---
