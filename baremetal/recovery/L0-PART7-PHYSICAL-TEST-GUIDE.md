# Part 7 · One L0 shutdown diagnostic run

**Ready for a single owner-confirmed diagnostic trial.** Can the added controller and transfer observations narrow the cause of the SYS_CTL3 failure? A useful trace can guide a small correction. [Verification and limitations](../../reports/l0-shutdown-diagnostic-verification.md).

| Item | Reviewed value |
| --- | --- |
| Profile and experiment | `L0`, `PR12-P7-L0-shutdown-diagnostics` |
| Artifact PR head / CI checkout | `5501593fc5f3cd8e7e2793e2ccf7fe4d7ee7c417` / `56d6c6181edf4df19aad58ef64faa849b1e37329` |
| Package / init / kernel | `p3-1cddbf2db531e` / `i3-bc85e77c5668b` / `l2-2fcc3f8ea0bac` |
| Recovery / diagnostics | `r3-96e78a2cbcf8a` / `rcv-diag-2` and `l0-cp11-1` |

## Prepare the spare card in Windows

Use the [original Part 7 download](https://github.com/CigThePig/ATM7039S/actions/runs/47074635275/artifacts/15704734591) and the launcher from the [matching Windows checkout](https://github.com/CigThePig/ATM7039S/archive/7711e83a8a84aa01f7ef981e9f98d51403427cf6.zip). Extract the repository ZIP. Save the intact CI ZIP as `ATM7039S-L0-Part7.zip` in Downloads. The [trusted request](approval-request-l0-part7.json) pins that archive and each boot file.

Use the original ATM7039S RG35XX and its verified spare Koriki v1.0 card. Cancel Windows format prompts. Keep any previous `baremetal\card-data` backup and copy it into the new checkout if needed. If the spare still contains an experiment, run `ATM7039S-BareMetal.cmd restore` and verify its four files and raw-region checks before continuing. Disconnect the handheld's USB cable for the entire trial.

From Command Prompt in the repository, substitute the actual downloaded ZIP path if Windows renamed it:

```cmd
ATM7039S-BareMetal.cmd prepare-part3 --profile L0 --part7 --package "%USERPROFILE%\Downloads\ATM7039S-L0-Part7.zip"
```

The tool checks the archive and all boot files, the card identification and original files, the raw boot region and backups. Type the displayed spare drive letter to confirm installation and this session. Verify all four post-install checks passed. Eject in Windows and insert the card in the powered-off handheld.

## Run 1 · No-input control

Frame the whole screen and power indicator. Use 60 FPS and lock camera exposure if available. Start recording before powering on. Press POWER normally and release it. Leave all buttons alone. Verify the **RECOVERY STAGE**, **L0**, expected recovery ID, `rcv-diag-2`, and green zImage CRC confirmation. Recovery should arm, finish its 15-second countdown and power off without Linux. Record 30 seconds after the screen goes dark. Stop on any deviation.

If the expected recovery and payload identity, no Linux launch and the off state are clear, proceed directly to Run 2 in the same session. A wrong identity, missing recovery, or uncertain power state ends the session. Keep the card inserted until the device is confirmed off.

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

Once definitely off, return the spare card to Windows. Run `ATM7039S-BareMetal.cmd restore`. The final log must report restored, all four original files verified and raw-region PASS. Eject the spare card, start Koriki normally and confirm that it shuts down normally. Preserve both original videos, any terminal photo, the preparation and restoration logs and the following notes:

- Last successful milestone, any unexpected movement, observed power state and how you confirmed it.
- The three timer counts if readable, the CP11 outcome, and any manual POWER and restart observations.
- Whether the QR pass began, reached its last frame and returned to the stable screen.

Record the four [independent outcomes](../../linux/README.md#experiment-record) and whether the trace answered anything about the failed write and verification read. For a captured QR failure, create a folder named `ATM7039S-L0-Part7-media` in Downloads and put a copy of the unedited failure video there. Keep the original. Save your notes as `observation.txt` in the same folder and run:

```cmd
ATM7039S-BareMetal.cmd collect --part7 --media "%USERPROFILE%\Downloads\ATM7039S-L0-Part7-media"
```

The decoder reports video progress, recovered QR frames versus expected, duplicates and missing frames. A complete match yields a verified record with the expected build and experiment IDs. Keep the reported ZIP, the original recordings and the raw Windows logs. The ZIP retains CRC-valid raw QR frames even when the full trace cannot be assembled. An incomplete capture stays incomplete. Report it without repeating the experiment.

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
