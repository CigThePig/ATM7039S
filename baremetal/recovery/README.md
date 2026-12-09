# ATM7039S recovery stage and Part 3 experiment profiles — operator guide

Use the [profile and trial guide index](#profile-and-trial-guide-index) to find the procedure, matching request, and result for an experiment. Use the exact archive and launcher named in its guide. See the [Linux development baseline](../../linux/README.md) for the next milestones.

[OBS-006 (RQ2)](../physical/2026-12-02-recovery-RQ2/README.md) observed seven automatic shutdowns, fresh confirmation, held-key rejection, hardware restart from INERT HALT, successful default shutdown and Koriki restoration. [OBS-007](../physical/2026-12-03-linux-L0/README.md) added Linux boot, failure containment, restart and recovery shutdown from that specific CP11 failure. The earlier intermittent recovery shutdown documented in [OBS-005](../physical/2026-12-02-recovery-RQ/README.md) is still unresolved. [OBS-009](../physical/2026-12-05-linux-L0-part7-and-dev/README.md#obs-009-l0-dev-completion-and-exit) records the owner-reported L0-DEV completion-state exit with verified restoration.

The [original recovery design](../../reports/recovery-and-instrumented-linux.md), [confirmation investigation](../../reports/physical-recovery-confirmation-investigation.md), and [intermittent shutdown investigation](../../reports/intermittent-pmic-shutdown-investigation.md) retain the earlier procedures, diagnostic revisions, and unresolved causes.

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
| L0 | Reviewed Linux automatic-shutdown diagnostic | OBS-007 established boot. The Part 7 instrumented build powered off twice in OBS-008. Shutdown reliability and the original failure mechanism remain open |
| L0-DEV | CPU0 Linux, inherited framebuffer, heartbeat and idle completion | Linux-side PMIC termination is compiled out. Completion and exit trial done in [OBS-009](../physical/2026-12-05-linux-L0-part7-and-dev/README.md); kept as the no-PMIC fallback |
| L1 | CP4–CP7 early kernel checkpoints | Use for a concrete pre-console boot regression and review the actual profile and recovery |
| L2 | Larger cross-stage snapshots, diagnostic record and optical export | Retained offline. A future physical experiment should activate only the reviewed measurements needed for its question |
| B | Direct Part 2 image set | Offline comparison only |

An ordinary contained CP11 failure allows the documented recovery attempt. Loss of that route or an uncertain power state blocks affected physical work.

## Profile and trial guide index

These guide and request files document specific packages. The launcher checks the package identity and the applicable approvals when preparing a card.

| Profile | Owner guide | Package request | Trial or successor |
| --- | --- | --- | --- |
| L0-BENCH | [Integrated controller and TF1 diagnostics](L0-BENCH-PHYSICAL-TEST-GUIDE.md) | [L0-BENCH](approval-request-l0-bench.json) | [OBS-012](../physical/2026-12-07-linux-L0-bench/README.md) |
| L0-GAMEPAD | [Full controller and UI trial](L0-GAMEPAD-PHYSICAL-TEST-GUIDE.md) | [L0-GAMEPAD](approval-request-l0-gamepad.json) | [OBS-010](../physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-010-l0-gamepad-openoyster-17-primary-controls) |
| L0-TF1 | [Single-sector TF1 read](L0-TF1-PHYSICAL-TEST-GUIDE.md) | [L0-TF1](approval-request-l0-tf1.json) | [OBS-011](../physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-011-tf1-read-only-sd-card-read) |
| L0-UI | [Early OpenOyster menu](L0-UI-PHYSICAL-TEST-GUIDE.md) | [L0-UI](approval-request-l0-ui.json) | Superseded by L0-GAMEPAD |
| L0-INPUT-GFX | [Graphical D-pad trial](L0-INPUT-GFX-PHYSICAL-TEST-GUIDE.md) | [L0-INPUT-GFX](approval-request-l0-input-gfx.json) | Full controller successor in OBS-010 |
| L0-INPUT | [D-pad console trial](L0-INPUT-PHYSICAL-TEST-GUIDE.md) | [L0-INPUT](approval-request-l0-input.json) | Full controller successor in OBS-010 |
| L0-DEV | [Completion and recovery](L0-DEV-PHYSICAL-TEST-GUIDE.md) | [L0-DEV](approval-request-l0-dev.json) | [OBS-009](../physical/2026-12-05-linux-L0-part7-and-dev/README.md#obs-009-l0-dev-completion-and-exit) |
| L0 Part 7 | [Instrumented Linux shutdown](L0-PART7-PHYSICAL-TEST-GUIDE.md) | [L0 Part 7](approval-request-l0-part7.json) | [OBS-008](../physical/2026-12-05-linux-L0-part7-and-dev/README.md#obs-008-part-7-instrumented-linux-shutdown) |
| L0 | [First Linux boot](L0-PHYSICAL-TEST-GUIDE.md) | [L0](approval-request-l0.json) | [OBS-007](../physical/2026-12-03-linux-L0/README.md) |
| RQ2 | [Recovery qualification with `rcv-diag-2`](PHYSICAL-TEST-GUIDE.md) | [RQ2](approval-request-rq.json) | [OBS-006](../physical/2026-12-02-recovery-RQ2/README.md) |
| RQ | [Historical `rcv-diag-1` guide](PHYSICAL-TEST-GUIDE-rcv-diag-1.md) | Superseded by RQ2 | [OBS-005](../physical/2026-12-02-recovery-RQ/README.md) |

## Optional timer measurement from Part 4

If a future timing question needs an independent reference, the recovery countdown is driven by the SoC timer T0 at its **nominal** 24 MHz (firmware constant, not measured). The video gives an independent reference: note the video timestamps of the first frame showing "15 s" and the frame where the number changes to "0 s" (or the "POWER OFF" screen). The stage's elapsed time between those events is 15 s × (24 MHz / f_true). With a 30 fps video and display updates once per second the uncertainty of one reading is about ±0.05 s over 15 s (±0.3 %); averaging A2, A4 and A7 reduces it. Do not use Linux uptime for this: Linux timekeeping uses the same T0.

## Collecting results

Option 4 decodes the QR frames (diag-2, the L2 pre-Linux record and the L2 Linux export), verifies them, runs the hardware-state reconciliation for Part 3 payloads and writes `Downloads\ATM7039S-part3-results-<time>.zip`. Option 2 restores every boot file the profile changed from the verified backups and re-checks the raw boot region.

For Part 7 use `collect --part7` to bind the trace to the exact reviewed identities. For L0-DEV use `collect --profile L0-DEV` to package notes and logs without QR processing. Both guides identify the original recordings to keep.
