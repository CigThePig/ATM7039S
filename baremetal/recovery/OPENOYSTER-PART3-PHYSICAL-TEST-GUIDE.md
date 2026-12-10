# OpenOyster PR #16 physical test session (L0-SYSTEM, L0-SMP, L0-USB, L0-MEDIA)

Use only the download named **atm7039s-OPENOYSTER-PART3-TEST-PACKAGE** linked from [PR #16](https://github.com/CigThePig/ATM7039S/pull/16). Extract the Actions archive. Keep the four inner profile ZIPs intact, and extract **ATM7039S-OPENOYSTER-WINDOWS.zip** into a new folder. That folder holds the tools and the requests for exactly these ZIPs (`PACKAGE.json` lists every hash and the source revision). Use the verified spare Koriki v1.0 card, never the original card. TF2 stays empty in every session.

None of these profiles has run on the handheld before. Each session is a separate boot, prepared and restored on its own. Run them in this order and stop the series if a session needs the recovery step twice.

| # | Profile | ZIP | What it checks |
| --- | --- | --- | --- |
| 1 | **L0-SYSTEM** | ATM7039S-OPENOYSTER-SYSTEM.zip | Integrated CPU0 system: Buildroot userspace, `oyster` launcher, read-only TF1 card, suite, display (corrected timing expectation) |
| 2 | **L0-SMP** | ATM7039S-OPENOYSTER-SUITE.zip | Four cores with the OBS-015 startup fix (isolated boot, no peripherals) |
| 3 | **L0-USB** | ATM7039S-OPENOYSTER-USB.zip | L0-SYSTEM plus USB device mode and the read-only `oyster-link` result link |
| 4 | **L0-MEDIA** | ATM7039S-OPENOYSTER-MEDIA.zip | L0-SYSTEM plus quiet audio playback, the double-buffered framebuffer and SDL games |

## Each session

1. Handheld off, USB unplugged. From Command Prompt in the tools folder (path to the intact profile ZIP):

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-SYSTEM --package "C:\path\ATM7039S-OPENOYSTER-SYSTEM.zip"
   ```

   The tool checks the ZIP against its request, the card against the Koriki v1.0 catalogue and the raw boot region (read-only), backs up the originals, and asks you to confirm the session.
2. Put the spare in TF1. At blue recovery check the green kernel CRC; at **ARMED**, tap and release POWER.
3. Do the profile's checks below. Photograph every result screen.
4. Hold POWER about 10 seconds and release when it restarts (15 seconds at most). Let blue recovery shut down. Then `ATM7039S-BareMetal.cmd restore`, and check that the spare boots Koriki and shuts down normally.

If the screen shows nothing for one minute, photograph it and do step 4. Linux never powers the handheld off itself.

## Checks

**L0-SYSTEM.** The launcher appears. *Hardware diagnostics → Hardware suite* (if its menu does not appear, press a D-pad direction once), then *Run all compatible tests*: photograph *Results* and the details of anything not PASS. The *Display* line now expects about 16.5 ms per frame (21.43 MHz pixel clock); report its period line. *Files/storage → Rescan and mount (read-only), Verify reference files, Read-only checks*. Move through every launcher page with the D-pad.
Success: launcher, suite results, partitions mounted `ro`, read-only checks PASS, display line PASS (period within 10 % of the timing; report the exact value).

**L0-SMP.** *Run all compatible tests*; photograph coherency and the local timer/IPI details.
Success: four CPUs online and the SMP tests PASS. A halt at boot (secondary core missed its acknowledgement) is a valid, reportable result.

**L0-USB.** As L0-SYSTEM, then connect USB to the computer. A COM port should appear. Run from the tools folder:

```cmd
python tools\oyster_link.py hello
python tools\oyster_link.py snapshot results-usb
```

Success: the port enumerates, `hello` answers, and the snapshot folder has a `manifest.sha256` that verifies. Send the folder.

**L0-MEDIA.** Turn the volume down first. In *Applications*:

1. *Audio and display report*: photograph it (sound card, `pixclk_hz`, `register_period_us`, `fb` line).
2. *Audio check (speaker, quiet)*: you should hear, quietly, a low tone, a higher tone, three low tones, one cut short, and one more. Photograph the `MEDIA` lines and the RESULT. Report whether the sound came from the speaker, and any click, hum or noise between tones.
3. Plug in headphones (speaker should go silent); *Audio check (headphones)*: report where you hear the tones. The report line `headphone jack` should say `on`.
4. *Display page flip*: a bar moves smoothly for about 3 seconds, then the launcher returns. Report whether the bar was visible, tearing, and the `FBFLIP frames` line.
5. Optional, needs the card tree: before step 1 of the session, copy the ZIP's `L0-MEDIA/card/openoyster` folder to the root of the spare card's boot partition. Then start *LTris* or *LBreakout2*. D-pad moves, A = Enter, B = Esc. Hold L1+R1 for 2 s to leave; the launcher must come back. Report if the game is invisible (possible display alpha issue) or the launcher does not return. Delete the `openoyster` folder from the card after the session.

Success: all `MEDIA ... PASS`, tones heard at low volume from the expected output, no sound after the check ends, flip PASS and the launcher restored.
Stop and recover if: loud or continuous sound, the speaker keeps playing after the check, the screen stays frozen on the flip bar, or the launcher does not return.

## What to report

For each session: profile, start/finish photos, every result screen, anything not PASS with its details, and how recovery and restore went. L0-USB also: the snapshot folder. L0-MEDIA also: what you heard and from where, headphone detection, the flip and game observations. The results are recorded as new observations; nothing in the PR is marked physically verified until then.
