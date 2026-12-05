# ATM7039S recovery stage and Part 3 experiment profiles — operator guide

**Current physical result (OBS-006, RQ2):** the exact `rcv-diag-2` recovery-only image passed three no-input controls, confirmation (140 ms / 7 samples, `rose 4004`, `old-mask rejects 7`), INERT HALT recovery by an approximately 10-second POWER hold and automatic restart, subsequent normal startup, and verified restoration followed by normal Koriki boot/shutdown. Seven automatic shutdowns were operator-observed, including a post-Koriki control and shutdown after a second INERT HALT reset with POWER held through recovery startup. [Physical record and limitations](../physical/2026-12-02-recovery-RQ2/README.md). The supplementary reset frame explicitly shows `POWER key HELD - release it first (not armed)` (CTL1 004F, CTL2 A680, reference 0680, pending 2000, zero errors); the owner confirmed shutdown after release. PB-1's defined physical qualification is satisfied for the INERT HALT route. The earlier intermittent shutdown cause remains unresolved; recovery from actual Linux failures is untested. Follow the [L0 guide](L0-PHYSICAL-TEST-GUIDE.md) and the exact-artifact handoff in PR #12 for the first Linux experiment. The repository approvals remain empty. The older procedures below are retained for context; the RQ2 guide and evidence supersede the original R test.

**Status (PR #12 part 4, corrective phase 2 — historical investigation):** the corrective image `r3-4fab1e8c876d1` (rcv-diag-1) booted and counted down correctly, but its first no-input control stopped safely with `SHUTDOWN FAILED – NOT RETRIED` / `SYS_CTL3 write/verify failed` (`42A0>42A0`). A repeat run powered off ([OBS-005](../physical/2026-12-02-recovery-RQ/README.md)). The cause is **unresolved**: the old screen cannot distinguish a write the PMIC did not apply, a late-visible write, a stale completion indication from the I2C controller and a stale read-back. The **diagnostic revision `rcv-diag-2`** keeps the power-down decisions identical. It adds a RAM-only termination record, per-transfer controller observations, a bounded read-only re-read window after a failed step, a classified failure screen and the starting `SYS_CTL0/1/3` values on the countdown screen. Report: [reports/pr12-intermittent-pmic-shutdown-investigation.md](../../reports/pr12-intermittent-pmic-shutdown-investigation.md). Guide: [PHYSICAL-TEST-GUIDE.md](PHYSICAL-TEST-GUIDE.md) (phase A: automatic shutdown three times; use `ATM7039S-BareMetal.cmd prepare-recovery` from a Command Prompt if menu option 7 closes the window). The approval request names only the new image; `prepare-recovery` refuses any other image even if it was approved earlier.

**Status (PR #12 part 4, corrective phase 1 — historical):** experiment A ran the Part 3 image `r3-072b7b9f1b82a` on the handheld. The countdown and the default power-off worked, but a brief press after ARMED blanked the screen instead of showing INERT HALT ([OBS-004](../physical/2026-12-02-recovery-A/README.md)). The probable cause is the `SYS_CTL2` configuration mask including the documented key-down pending bit 2 (supported, **not physically confirmed**). The corrective image `rcv-diag-1` is built as a separate recovery-only package, with its own [step-by-step guide](PHYSICAL-TEST-GUIDE.md) and an **inactive** exact-hash approval request ([approval-request-rq.json](approval-request-rq.json); `ATM7039S-BareMetal.cmd` options 6 and 7). Report: [reports/pr12-physical-recovery-confirmation-investigation.md](../../reports/pr12-physical-recovery-confirmation-investigation.md). `approvals.json` stays empty in the repository; L0, L1 and L2 are not approved.

Part 3 status (historical): **Status: implemented and validated offline (PR #12 part 3). NOTHING here is approved for physical execution.** `approvals.json` is empty; `ATM7039S-BareMetal.cmd` option 5 refuses every profile until the owner adds an approval naming one profile and the exact SHA-256 of each of its boot files (Part 4). Technical report: [reports/pr12-recovery-and-instrumented-linux.md](../../reports/pr12-recovery-and-instrumented-linux.md).

## What the recovery stage does (every experimental boot)

1. The original U-Boot loads the composite `uImage` and jumps to it. The recovery stage starts (R0) and shows a **blue** status bar "RECOVERY STAGE – Linux NOT started – default: POWER OFF", the profile, the build identities and a large countdown (15 s, fixed in the build).
2. **To start Linux** (profiles L0/L1/L2): if the POWER button is still held from switching on, release it; wait until the bottom line says **ARMED** (green; the button must be seen released for 1 s); then press POWER **once, briefly** (about a quarter of a second; 0.08–2 s is accepted) and release it. The press must be finished before the countdown reaches 0.
3. **To power off**: do nothing. At 0 the stage performs the PR #11 PMIC power-down (magenta "POWER OFF" screen; the screen and backlight should go dark within about 1 s).
4. A button held at start-up, held for more than 2 s, bouncing, or unreadable is **never** a start: it only delays arming. A press that is still in progress at 0 s does not count.
5. After a valid press the screen turns green ("CONFIRMED"), then shows **R3: STARTING LINUX** with four small tiles in the top row (blue, blue, green, cyan). Linux then replaces that screen with kernel text (framebuffer console) when it gets that far.

If anything is wrong (no verified timer, unreadable power key, corrupted kernel, invalid device tree, unexpected CPU state) the stage refuses to start Linux, says why in red, and powers off. If the power-off itself cannot be done it shows **SHUTDOWN FAILED – NOT RETRIED** and halts. Since rcv-diag-2 the screen names the failure category (initial read, write, read-back, mismatch with the register unchanged / wrong / other bits changed, invalid prerequisite, or command issued but power stayed on), shows every step (unattempted steps say NOT ATTEMPTED), the controller status of each transfer, and up to 8 read-only re-reads of the failed register over 200 ms.

### Recovering from a hung Linux boot (PB-1 physical qualification passed for INERT HALT; Linux recovery untested)

Hold POWER for about **10 seconds**. The PMIC's long-press reset (8 s on this unit, `SYS_CTL2 = 0x2680`, OBS-003) restarts the handheld; the original firmware loads the same card, so the **recovery stage starts again**. Release the button, do not press again, and let the countdown power the device off. Nothing needs the card to be removed while powered.

## Profiles

| Profile | Purpose | Replaces on the spare card | Status |
|---|---|---|---|
| **R** | Recovery qualification. No Linux. A confirmed press shows **INERT HALT** (orange): a deliberate halt that stands for an unsuccessful boot | `uImage` only | r3-072b7b9f1b82a: experiment A **failed** at confirmation (default power-off passed). RQ2 `rcv-diag-2`: physical qualification passed, including held-button-through-reset rejection ([OBS-006](../physical/2026-12-02-recovery-RQ2/README.md)) |
| **L0** | First minimal Linux boot: unchanged Part 2 kernel, `/init` with report, heartbeat and the reviewed power-down | `uImage`, `ramdisk.img`, `kernel.dtb`, `uEnv.txt` | offline validated; R qualification satisfied; needs exact artifact/safety review + owner approval (experiment B) |
| **L1** | L0 + kernel checkpoint markers (green tiles CP4–CP7 in the top row before the console appears) | same four files | offline validated; only if useful after L0 (experiment C) |
| **L2** | L1 + pre-Linux snapshot and QR export, Linux diagnostics, final QR export (3 cycles), power-down | same four files | offline validated; last (experiment D) |
| B | Direct Part 2 image set | — | offline comparison only, never for the handheld |

## Part 4 sequence (each step needs its own owner approval)

Always: spare card only (never the known-good card), **USB power disconnected** (battery only; with a charger the PMIC cannot enter S4 and the power-off will report failure), a phone filming the whole screen from before power-on, the operator observation record filled in.

### Experiment A — recovery qualification (profile R)

Prepare: `ATM7039S-BareMetal.cmd` → 5 → `R` (needs the R approval). Then, filming throughout:

| Step | Action | Pass criterion |
|---|---|---|
| A1 | Power on normally (hold ~3 s, release) | recovery screen with profile R and the countdown appears |
| A2 | Do nothing | at 0 s "POWER OFF"; screen and backlight dark within ~1 s; stays dark 30 s |
| A3 | Power on again | the recovery screen appears again (normal power-on after the stage's power-off) |
| A4 | Keep holding POWER after the recovery screen appears, past 0 s (release before 8 s total hold) | never "CONFIRMED"; the bottom line shows "HELD … not armed"; power-off after release |
| A5 | Power on; wait for ARMED; press briefly once | "CONFIRMED", then the orange **INERT HALT** screen (stands for a hung Linux) |
| A6 | Hold POWER ~10 s | PMIC reset: the recovery screen appears again; **no** "CONFIRMED" without a new press |
| A7 | Release; do nothing | power-off at 0 s, dark and stays dark |
| A8 | Restore the card (option 2) and boot it | normal Koriki boot |

Stop physical testing if any step fails. If the screen never goes dark: see "Shutdown failed" below.

### Experiment B — first minimal Linux boot (profile L0)

Only after RQ2 recovery qualification passed, the residual shutdown risk and exact L0 artifact/safety review are complete, and the owner approved the exact L0 build and all four boot-file hashes. Power on, wait for ARMED, press briefly. Record: R3 screen, kernel text (CP8), `ATM7039S-USERSPACE-OK (CP9)`, three heartbeats with "advancing" timer interrupts, "automatic power-off in N s", dark screen. If the screen stays unchanged for 2 minutes at any point: photograph it, hold POWER ~10 s (reset into recovery), release, let it power off.

### Decision tree

| Outcome | Next |
|---|---|
| A fails at any step | stop; investigate; no Linux experiment |
| B reaches CP9 and powers off | preserve the evidence; the fundamental path works. Use L2 (D) for the full hardware-state record when approved; L1 adds little |
| B stops on the R3 screen (no kernel text) | recover (hold 10 s), then use L1 (C): its tiles locate the stop (none = decompressor/early kernel; CP4/CP5 = before the interrupt controller; CP6 = timer initialisation; CP7a without CP7 = no timer interrupt delivered) |
| B shows kernel text but stops before CP9 | recover; photograph the last lines; investigate that failure (no new layers) |
| B reaches CP9 but heartbeats say NOT-ADVANCING | timer interrupt delivery problem: investigate before D |
| C identifies a stop | investigate that stop; do not add L2 |
| D: Linux runs but the diagnostics or export fail | Linux is fine; isolate the diagnostic implementation (L0 remains the reference) |
| any termination fails ("SHUTDOWN FAILED") | stop further experiments until understood |

## Shutdown failed

1. The screen shows the failure and the PMIC values; the CPU is halted (no storage or bus activity). Photograph it.
2. Unplug USB power if connected; wait 30 s (nothing is retried).
3. Hold POWER ~10 s: the PMIC reset restarts into the recovery stage; release and let the countdown power off (if that also fails, the same failure screen appears: then follow the PR #11 procedure in [power-management-shutdown.md](../../reports/power-management-shutdown.md) §7).

## Timer frequency measurement (Part 4, any profile)

The recovery countdown is driven by the SoC timer T0 at its **nominal** 24 MHz (firmware constant, not measured). The video gives an independent reference: note the video timestamps of the first frame showing "15 s" and the frame where the number changes to "0 s" (or the "POWER OFF" screen). The stage's elapsed time between those events is 15 s × (24 MHz / f_true). With a 30 fps video and display updates once per second the uncertainty of one reading is about ±0.05 s over 15 s (±0.3 %); averaging A2, A4 and A7 reduces it. Do not use Linux uptime for this: Linux timekeeping uses the same T0.

## Collecting results

Option 4 decodes the QR frames (diag-2, the L2 pre-Linux record and the L2 Linux export), verifies them, runs the hardware-state reconciliation for Part 3 payloads and writes `Downloads\ATM7039S-part3-results-<time>.zip`. Option 2 restores every boot file the profile changed from the verified backups and re-checks the raw boot region.
