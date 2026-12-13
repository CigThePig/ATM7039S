# OpenOyster PR #17 physical test session (L0-MEDIA, L0-SMP, L0-SYSTEM)

These are **corrective execution candidates**, not validated builds. PR #16 results stand ([OBS-016–019](../physical/2026-12-12-openoyster/README.md)). Do not reuse any PR #16 download: its L0-MEDIA failed at handoff (OBS-019). The PR #16 four-session procedure is in this file's history at commit `5fc1995`.

Use only the download named **atm7039s-OPENOYSTER-PART3-TEST-PACKAGE** linked from [PR #17](https://github.com/CigThePig/ATM7039S/pull/17). Extract the Actions archive. Keep the inner profile ZIPs intact, and extract **ATM7039S-OPENOYSTER-WINDOWS.zip** into a new folder: it holds the tools and the requests for exactly these ZIPs. `PACKAGE.json` lists every hash, the build identities and the source revision; check that the build you prepared matches it. Use the verified spare Koriki v1.0 card, never the original card. TF2 stays empty.

Each session is a separate boot, prepared and restored on its own. Run them in this order. Stop the series if a session needs the recovery step twice.

| # | Profile | ZIP | What changed since PR #16 | What it checks |
| --- | --- | --- | --- | --- |
| 1 | **L0-MEDIA** | ATM7039S-OPENOYSTER-MEDIA.zip | OBS-019 fix: the console framebuffer is registered first (patch 0013); now built on L0-USB | Linux console and launcher appear; audio, page flip, games; USB snapshot |
| 2 | **L0-SMP** | ATM7039S-OPENOYSTER-SUITE.zip | TWD clock from the device tree (75 MHz); new local timer/IPI test; mailbox disarm before release | Four cores, local timer rate, IPIs |
| 3 | **L0-SYSTEM** | ATM7039S-OPENOYSTER-SYSTEM.zip | Watchdog interrupt type (PPI14 warning); Results label position | Regression check of the OBS-016 PASS |

ATM7039S-OPENOYSTER-USB.zip (L0-USB) is included for an isolated retest only if L0-MEDIA's USB link fails. It is not part of this session.

## Each session

1. Handheld off, USB unplugged. From Command Prompt in the tools folder (path to the intact profile ZIP):

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-MEDIA --package "C:\path\ATM7039S-OPENOYSTER-MEDIA.zip"
   ```

   The tool checks the ZIP against its request, the card against the Koriki v1.0 catalogue and the raw boot region (read-only), backs up the originals, and asks you to confirm the session.
2. Put the spare in TF1. At blue recovery check the green kernel CRC; at **ARMED**, tap and release POWER.
3. Run the checks below. Keep one result photo for each check, plus the details of any problem.
4. Hold POWER about 10 seconds and release when it restarts (15 seconds at most). Let blue recovery shut down. Then run `ATM7039S-BareMetal.cmd restore`, and check that the spare boots Koriki and shuts down normally.

If the screen shows nothing new for one minute after `R3: STARTING LINUX`, photograph it. For L0-MEDIA, first try the USB snapshot (below): the link may work even when the screen does not. Then do step 4. Linux never powers the handheld off itself.

## Checks

**1. L0-MEDIA.** Turn the volume down first.

- Boot: after `R3: STARTING LINUX`, kernel text should appear on the screen, then the launcher. Report how far it got. This is the OBS-019 correction.
- First confirm the original launcher works. Open **Applications → OpenOyster Home**. No card folder is needed. Move between covers, press A twice to play Pearl Dive, then B twice to return. Try X to favourite, L1/R1 for tabs, Select for Library filters and Menu for quick settings. In Tools, open System monitor and press B to return. Look for missed presses, flicker or tearing. B from Home then A returns to Applications. Hold L1 + R1 for 2 seconds if Home hangs. Report Home separately and keep testing from the original launcher if it fails. If the launcher cannot be recovered, try the USB snapshot and use the POWER recovery step.
- *Hardware diagnostics → Hardware suite → Run all compatible tests*: photograph *Results*.
- In *Applications*:
  1. *Audio and display report*: photograph it (sound card, `pixclk_hz`, `register_period_us`, `fb` line).
  2. *Audio check (speaker, quiet)*: you should hear, quietly, a low tone, a higher tone, three low tones, one cut short, and one more. Photograph the `MEDIA` lines and the RESULT. Report whether the sound came from the speaker, and any click, hum or noise between tones.
  3. Plug in headphones (the speaker should go silent). *Audio check (headphones)*: report where you hear the tones. The report line `headphone jack` should say `on`. Unplug them.
  4. *Display page flip*: a bar moves smoothly for about 3 seconds, then the launcher returns. Report whether the bar was visible, any tearing, and the `FBFLIP frames` line.
  5. Optional SDL game. Before preparing L0-MEDIA, check the spare card's FAT boot partition. If it already has an `openoyster` folder, leave it alone and skip this check. Otherwise copy the ZIP's `L0-MEDIA/card/openoyster` folder to the root of that partition. Start *LTris* or *LBreakout2*. D-pad moves, A = Enter, B = Esc. Hold L1+R1 for 2 s to leave. Report whether you could see and control the game and return to the launcher. After restoring, remove the folder only if you copied it for this session.
- Last, connect USB to the computer. A COM port should appear. From the tools folder:

  ```cmd
  python tools\oyster_link.py hello
  python tools\oyster_link.py snapshot results-media
  ```

  `hello` should show L0-MEDIA. Send the whole `results-media` folder: it holds the kernel log, the suite results and the framebuffer/console and audio state. After Home runs, look for `run__oyster__home.json` with rendering times and peak memory. Missing UI data does not invalidate other checks. Items marked `ABSENT (optional)` are normal for devices a profile does not have.

Success: kernel text and launcher visible; suite results; all `MEDIA ... PASS`; tones heard at low volume from the expected output; no sound after the check ends; flip PASS and the launcher restored; snapshot PASS.
Stop and recover if: loud or continuous sound, the speaker keeps playing after the check, the screen stays frozen on the flip bar, or the launcher does not return.

**2. L0-SMP.** *Run all compatible tests*; photograph *Results*, then the details of *cpus* and *irqs* (local timers and IPIs).
The *irqs* page now reports the timer rate the kernel uses (`timer ... kHz`, expected about 75000), the measured HZ, ticks per CPU while every CPU is busy for one second (expected range shown), and IPIs per CPU from a deliberate ping-pong. Photograph the whole page. Also photograph the *log* details.
Success: four CPUs online, *irqs* PASS with every CPU in range, no `smp_twd: clock not found` in the log. A halt at boot (a secondary core missed its acknowledgement) is a valid, reportable result. An *irqs* PARTIAL with a CPU "out of range" means the 75 MHz timer clock is wrong: report the numbers.

**3. L0-SYSTEM.** The launcher appears. *Hardware diagnostics → Hardware suite → Run all compatible tests*: photograph *Results* (the build label above the first row should no longer overlap it) and the details of anything not PASS, and the *log* details (the `GIC: PPI14 is secure or misconfigured` warning should be gone). *Files and storage → Rescan and mount (read-only), Verify reference files, Read-only checks*.
Success: as OBS-016 (launcher, suite results, partitions mounted `ro`, read-only checks PASS, display line PASS), without the PPI14 warning.

## What to report

For each session, report **PASS** if all required results match, **PARTIAL** if some work, **FAIL** for an attempted check that fails, or **BLOCKED** if a prerequisite prevents the check. Include the package build identity from the boot screen or `hello`, any error details, and whether recovery, restore and Koriki worked. For L0-MEDIA, include how far the boot got, where you heard the tones, headphone detection, what happened during the flip and the optional game, and the snapshot folder.
