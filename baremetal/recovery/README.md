# ATM7039S recovery stage and Part 3 experiment profiles — operator guide

[Part 7 L0 shutdown diagnosis](L0-PART7-PHYSICAL-TEST-GUIDE.md) and [Part 8 L0-DEV completion and reset](L0-DEV-PHYSICAL-TEST-GUIDE.md) are distinct sessions. Use the exact download and the launcher command in the appropriate guide. [Linux baseline and progression policy](../../linux/README.md).

[OBS-006 (RQ2)](../physical/2026-12-02-recovery-RQ2/README.md) observed seven automatic shutdowns, fresh confirmation, held-key rejection, hardware restart from INERT HALT, successful default shutdown and Koriki restoration. [OBS-007](../physical/2026-12-03-linux-L0/README.md) added Linux boot, failure containment, restart and recovery shutdown from that specific CP11 failure. The earlier intermittent recovery shutdown documented in [OBS-005](../physical/2026-12-02-recovery-RQ/README.md) is still unresolved. [OBS-009](../physical/2026-12-05-linux-L0-part7-and-dev/README.md#obs-009-l0-dev-completion-and-exit) records the owner-reported L0-DEV completion-state exit with verified restoration.

**Status (PR #12 part 4, corrective phase 2 — historical investigation):** the corrective image `r3-4fab1e8c876d1` (rcv-diag-1) booted and counted down correctly, but its first no-input control stopped safely with `SHUTDOWN FAILED – NOT RETRIED` / `SYS_CTL3 write/verify failed` (`42A0>42A0`). A repeat run powered off ([OBS-005](../physical/2026-12-02-recovery-RQ/README.md)). The cause is **unresolved**: the old screen cannot distinguish a write the PMIC did not apply, a late-visible write, a stale completion indication from the I2C controller and a stale read-back. The **diagnostic revision `rcv-diag-2`** keeps the power-down decisions identical. It adds a RAM-only termination record, per-transfer controller observations, a bounded read-only re-read window after a failed step, a classified failure screen and the starting `SYS_CTL0/1/3` values on the countdown screen. Report: [reports/intermittent-pmic-shutdown-investigation.md](../../reports/intermittent-pmic-shutdown-investigation.md). Guide: [PHYSICAL-TEST-GUIDE.md](PHYSICAL-TEST-GUIDE.md) (phase A: automatic shutdown three times; use `ATM7039S-BareMetal.cmd prepare-recovery` from a Command Prompt if menu option 7 closes the window). The approval request names only the new image; `prepare-recovery` refuses any other image even if it was approved earlier.

**Status (PR #12 part 4, corrective phase 1 — historical):** experiment A ran the Part 3 image `r3-072b7b9f1b82a` on the handheld. The countdown and the default power-off worked, but a brief press after ARMED blanked the screen instead of showing INERT HALT ([OBS-004](../physical/2026-12-02-recovery-A/README.md)). The probable cause is the `SYS_CTL2` configuration mask including the documented key-down pending bit 2 (supported, **not physically confirmed**). The corrective image `rcv-diag-1` is built as a separate recovery-only package, with its own [step-by-step guide](PHYSICAL-TEST-GUIDE.md) and an **inactive** exact-hash approval request ([approval-request-rq.json](approval-request-rq.json); `ATM7039S-BareMetal.cmd` options 6 and 7). Report: [reports/physical-recovery-confirmation-investigation.md](../../reports/physical-recovery-confirmation-investigation.md). `approvals.json` stays empty in the repository; L0, L1 and L2 are not approved.

Part 3 status (historical): **Status: implemented and validated offline (PR #12 part 3). NOTHING here is approved for physical execution.** `approvals.json` is empty; `ATM7039S-BareMetal.cmd` option 5 refuses every profile until the owner adds an approval naming one profile and the exact SHA-256 of each of its boot files (Part 4). Technical report: [reports/recovery-and-instrumented-linux.md](../../reports/recovery-and-instrumented-linux.md).

## What the recovery stage does (every experimental boot)

1. The original U-Boot loads the composite `uImage` and jumps to it. The recovery stage starts (R0) and shows a **blue** status bar "RECOVERY STAGE – Linux NOT started – default: POWER OFF", the recovery profile (L0 on both L0 and L0-DEV), the build identities and a large countdown (15 s, fixed in the build).
2. **To start Linux** (profiles L0/L0-DEV/L1/L2): if the POWER button is still held from switching on, release it; wait until the bottom line says **ARMED** (green; the button must be seen released for 1 s); then press POWER **once, briefly** (about a quarter of a second; 0.08–2 s is accepted) and release it. The press must be finished before the countdown reaches 0.
3. **To power off**: do nothing. At 0 the stage performs the PR #11 PMIC power-down (magenta "POWER OFF" screen; the screen and backlight should go dark within about 1 s).
4. A button held at start-up, held for more than 2 s, bouncing, or unreadable is **never** a start: it only delays arming. A press that is still in progress at 0 s does not count.
5. After a valid press the screen turns green ("CONFIRMED"), then shows **R3: STARTING LINUX** with four small tiles in the top row (blue, blue, green, cyan). Linux then replaces that screen with kernel text (framebuffer console) when it gets that far.

If anything is wrong (no verified timer, unreadable power key, corrupted kernel, invalid device tree, unexpected CPU state) the stage refuses to start Linux, says why in red, and powers off. If the power-off itself cannot be done it shows **SHUTDOWN FAILED – NOT RETRIED** and halts. Since rcv-diag-2 the screen names the failure category (initial read, write, read-back, mismatch with the register unchanged / wrong / other bits changed, invalid prerequisite, or command issued but power stayed on), shows every step (unattempted steps say NOT ATTEMPTED), the controller status of each transfer, and up to 8 read-only re-reads of the failed register over 200 ms.

### One hardware recovery attempt

With USB disconnected, hold POWER continuously for about **10 seconds**. Release when restart becomes apparent and by **15 seconds**. Leave recovery alone and record whether its default countdown powers the handheld off. Stop with the card inserted if restart fails, recovery fails, or the power state is uncertain. Do not remove a card while the device is powered. For unusual heat, smell, smoke or swelling, stop immediately. [Observed recovery scope](../../linux/README.md).

## Profiles

| Profile | Use | Current disposition |
| --- | --- | --- |
| R / RQ2 | Recovery-only, with a deliberate INERT HALT when confirmed | Physically qualified for the specific RQ2 procedure in OBS-006 |
| L0 | Reviewed Linux automatic-shutdown diagnostic | OBS-007 physically established boot. The instrumented Part 7 candidate goes through the separate exact-archive handoff |
| L0-DEV | CPU0 Linux, inherited framebuffer, heartbeat and idle completion | Linux-side PMIC termination is compiled out. Completion and exit trial done in [OBS-009](../physical/2026-12-05-linux-L0-part7-and-dev/README.md); kept as the no-PMIC fallback |
| L1 | CP4–CP7 early kernel checkpoints | Use for a concrete pre-console boot regression and review the actual profile and recovery |
| L2 | Larger cross-stage snapshots, diagnostic record and optical export | Retained offline. A future physical experiment should activate only the reviewed measurements needed for its question |
| B | Direct Part 2 image set | Offline comparison only |

The original Part 4 A–D sequence is documented in the [historical Part 3 report](../../reports/recovery-and-instrumented-linux.md). The current [Part 7 guide](L0-PART7-PHYSICAL-TEST-GUIDE.md) covers the expected CP11 failure and evidence capture. An ordinary contained CP11 failure allows the documented recovery attempt. Loss of that route or an uncertain power state blocks affected physical work.

## Optional timer measurement from Part 4

If a future timing question needs an independent reference, the recovery countdown is driven by the SoC timer T0 at its **nominal** 24 MHz (firmware constant, not measured). The video gives an independent reference: note the video timestamps of the first frame showing "15 s" and the frame where the number changes to "0 s" (or the "POWER OFF" screen). The stage's elapsed time between those events is 15 s × (24 MHz / f_true). With a 30 fps video and display updates once per second the uncertainty of one reading is about ±0.05 s over 15 s (±0.3 %); averaging A2, A4 and A7 reduces it. Do not use Linux uptime for this: Linux timekeeping uses the same T0.

## Collecting results

Option 4 decodes the QR frames (diag-2, the L2 pre-Linux record and the L2 Linux export), verifies them, runs the hardware-state reconciliation for Part 3 payloads and writes `Downloads\ATM7039S-part3-results-<time>.zip`. Option 2 restores every boot file the profile changed from the verified backups and re-checks the raw boot region.

For Part 7 use `collect --part7` to bind the trace to the exact reviewed identities. For L0-DEV use `collect --profile L0-DEV` to package notes and logs without QR processing. Both guides identify the original recordings to keep.
