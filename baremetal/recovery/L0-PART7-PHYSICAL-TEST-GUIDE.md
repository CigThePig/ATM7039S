# Part 7 · One L0 shutdown diagnostic run

**Current disposition: NO-GO.** The [Part 7 verification report](../../reports/pr12-part7-verification.md) records the artifact checks and remaining gates. Before starting, wait for [PR #12](https://github.com/CigThePig/ATM7039S/pull/12) to identify the exact reviewed download and its Part 7 request. This experiment investigates the SYS_CTL3 failure. The same shutdown check can still fail and require one hardware reset.

Use the original Actions ATM7039S RG35XX, a verified **spare** Koriki v1.0 card and battery power. Keep USB disconnected during handheld execution and leave the known-good card alone. The existing [L0 guide](L0-PHYSICAL-TEST-GUIDE.md) remains the source for the demonstrated power and recovery procedure. Part 7 adds a review checkpoint after the no-input control.

## Windows setup and baseline

1. Download the exact repository ZIP and CI artifact linked in PR #12. Extract the repository ZIP to a new folder. Save the original CI ZIP in Downloads as `atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip`. Keep it zipped.
2. Copy the complete `baremetal\card-data` folder from the existing repository into the new folder's `baremetal` folder. Keep the old copy. Verify that the new repo contains `baremetal\card-data\backup\uImage.koriki-v1.0` and the four-file backups used for restoration.
3. With the handheld confirmed off, put the spare card in the PC. Cancel any Windows format prompt. From the new repository folder, open Command Prompt by typing `cmd` in the File Explorer address bar. Run `ATM7039S-BareMetal.cmd restore` and confirm the spare card drive. Review its `result: restored`, four boot-file checks and raw-region PASS rows. Stop on any warning.
4. Eject the spare card and verify that Koriki starts and shuts down normally in the handheld. Record that observation. Only once it is fully off, return the spare card to the PC.
5. Review the Part 7 request linked in PR #12. In the same Command Prompt, run the approval command. Check the experiment, package, source, recovery ID, all four hashes and downloaded ZIP identity against the reviewed request. The program's confirmation is specific to Part 7. Type it only if you approve this exact experiment locally.
6. Run the install command. Verify that all four lines say written and verified. Keep the preparation log. If the check fails, leave the card in the PC and review the log. Eject it in Windows, then insert it in the powered-off handheld.

```cmd
ATM7039S-BareMetal.cmd approve-l0 --part7 --package "%USERPROFILE%\Downloads\atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip"
ATM7039S-BareMetal.cmd prepare-part3 --profile L0 --package "%USERPROFILE%\Downloads\atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip"
```

## Run 1 · No-input control

Frame the whole screen and power indicator. Use 60 FPS and lock camera exposure if available. Start recording before powering on. Press POWER normally and release it. Leave all buttons alone. Verify the **RECOVERY STAGE**, **L0**, expected recovery ID, `rcv-diag-2`, and green zImage CRC confirmation. Recovery should arm, finish its 15-second countdown and power off without Linux. Record 30 seconds after the screen goes dark. Stop on any deviation.

**Review checkpoint.** Preserve this clip and verify the expected recovery and payload lines, no Linux launch and the observed powered-off state before the intentional run. If any milestone is doubtful, end the experiment with the spare card installed until the device is confirmed off.

## Run 2 · One intentional Linux boot

1. With the handheld off and USB disconnected, start a separate video. Power on normally, release POWER, and check the same recovery and payload identities.
2. Wait for **ARMED**. Press POWER once for about a quarter-second and release. Leave the buttons alone afterward.
3. Look for `R3: STARTING LINUX`, CP9, the exact /init build, three heartbeats with advancing timer IRQ counts, and CP11 with backend `atm7039s` and a roughly ten-second countdown. Film continuously. Linux uptime and the camera clock are separate observations. Record a zero with `NOT-ADVANCING` exactly as shown. The screen uses the same zero for a missing counter, which a complete failure export labels `unavailable`.
4. If the screen goes dark, keep filming for 30 seconds. Record whether the power indicator and any other ordinary power signals suggest an off state. There are no post-power-off QR frames.
5. If CP11 ends in a failure, keep filming. Its two QR passes show **FRAME / TOTAL | PASS**. Keep the full QR in frame, and keep recording until the stable shutdown failure screen returns. The sequence can take roughly 90 seconds at the cap, plus encoding. Photograph the entire stable screen. If QR is unavailable, collect the screen anyway. A video with missing QR frames is still evidence.
6. After the terminal screen returns, allow 30 seconds before the one recovery attempt. For a stuck QR with no progress, use the stall rule below. No repeat Linux attempt is part of this experiment.

## If a result differs

| Observation | Action |
| --- | --- |
| Completely dark with no power indication, including repeated unresponsive startup | Preserve the recording and end the experiment. Do not repeatedly power on or reseat the card. Leave it inserted while power state is uncertain. |
| Wrong identity, failed CRC, unexpected confirmation or launch refused | Film the message. Allow any default recovery shutdown to finish and end the experiment. |
| R3 or Linux screen stalls, panic, or fixed QR for two minutes | Film the last screen. If the device remains powered, use the one recovery attempt. If state is uncertain, leave the card inserted and stop. |
| Timer counts fail to advance | Record them and allow the planned termination to finish if progress continues. End the experiment regardless of termination outcome. |
| CP11 failure | Record both QR cycles where available and the terminal screen, then recover once. |
| Unexpected restart | Release POWER if held, let recovery run by default and end the experiment. |
| Unusual heat, swelling, smoke or smell | Stop immediately and keep USB disconnected. Do not handle a hot or visibly damaged unit. |

**One recovery attempt.** Disconnect USB if it was connected. Hold POWER continuously for roughly ten seconds and release when hardware restart becomes apparent, and by 15 seconds at the latest. If recovery returns, leave the buttons alone and let it count down and shut down. Record for 30 seconds after it goes dark. If the restart fails, another shutdown failure occurs, or the power state is uncertain, stop with the card inserted. Never remove the card while the device is powered or its state is uncertain.

## Restore and collect

Once definitely off, return the spare card to Windows. Run `ATM7039S-BareMetal.cmd restore`. The final log must report restored, all four original files verified and raw-region PASS. Eject the spare card, start Koriki normally and confirm that it shuts down normally. Preserve both original videos, any terminal photo, the preparation log, both restore logs and the following notes:

- Last successful milestone, any unexpected movement, observed power state and how you confirmed it.
- The three timer counts if readable, the CP11 outcome, and any manual POWER and restart observations.
- Whether the QR pass began, reached its last frame and returned to the stable screen.

For a captured QR failure, create a folder named `ATM7039S-L0-Part7-media` in Downloads and put a copy of the unedited failure video there. Keep the original. Save your notes as `observation.txt` in the same folder and run:

```cmd
ATM7039S-BareMetal.cmd collect --part7 --media "%USERPROFILE%\Downloads\ATM7039S-L0-Part7-media"
```

The decoder reports video progress, recovered QR frames versus expected, duplicates and missing frames. A complete match yields a verified record with the expected build and experiment IDs. Keep the reported ZIP, the original recordings and the raw Windows logs. An incomplete capture stays incomplete. Report it without repeating the experiment.

## How the result will be used

| Outcome | Engineering decision |
| --- | --- |
| Shutdown appears successful through the diagnostic candidate | Record the observed power state and compare boot and timer milestones. This single success does not verify a transport mechanism or qualify automatic shutdown. |
| SYS_CTL3 failure and new CECB/EXEC/BBB or FIFO anomaly | A complete trace can meet the diagnostic objective while shutdown remains unqualified. Review the original bytes and the write and verification-read rows together against the pinned code before deciding whether a correction is justified. |
| SYS_CTL3 failure and coherent controller trace | Keep delayed visibility, stale data and target-side write loss open. Decide whether a separate observation would distinguish them. |
| Different termination failure | Investigate the reported prerequisite or transfer stage first. |
| Diagnostic failure with working Linux | Preserve the milestone and document recording or display limitation. No immediate repeat is warranted. |
| Linux boot regression | Stop at the last verified milestone and compare the candidate ramdisk against OBS-007. |
| Recovery regression or pre-recovery startup anomaly | Hold further L0 work until the startup or recovery behavior has been reviewed. |
