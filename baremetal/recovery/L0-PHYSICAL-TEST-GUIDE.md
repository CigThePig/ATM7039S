# L0 first Linux boot on the original RG35XX

> Historical guide for the completed OBS-007 session. Use [Part 7 L0](L0-PART7-PHYSICAL-TEST-GUIDE.md) or [L0-DEV](L0-DEV-PHYSICAL-TEST-GUIDE.md) for a current experiment.

Use the **original Actions ATM7039S RG35XX**, the **spare Koriki v1.0 microSD card**, and **battery power only**. Keep USB disconnected during both runs. Leave the known-good card and original backup alone.

Use the [verified CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534/artifacts/15643293796) and the exact repository ZIP linked in [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). Review the [inactive L0 approval request](approval-request-l0.json). The repository ZIP supplies the card tool and the request. The separate CI ZIP supplies the four files to be tested. Keep the CI ZIP zipped.

## Prepare the spare card in Windows

1. Open the [L0 handoff in PR #12](https://github.com/CigThePig/ATM7039S/pull/12). Download the two ZIPs it lists for L0. Extract the repository ZIP to a new folder. Save the CI ZIP into Downloads as `atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip`.
2. **Copy** `baremetal\card-data` from the old repository folder into the new folder's `baremetal` folder. Check that the new folder contains `baremetal\card-data\backup\uImage.koriki-v1.0`. Keep both copies. The spare card still contains RQ2. With the handheld off, remove the spare card and insert it into the PC. Cancel any Windows request to format the card.
3. In File Explorer, open the new folder containing `ATM7039S-BareMetal.cmd`. Click the address bar, type `cmd`, and press Enter. Use this Command Prompt for the commands below. Confirm the spare card's actual drive letter when prompted. Allow the Windows administrator prompt for the read-only raw boot check.
4. Run `ATM7039S-BareMetal.cmd restore`. It should report that the original Koriki uImage is verified. Open the printed restore log and check `"result": "restored"` and that all rows in `raw_checks_after` are `PASS`. If the tool stops or warns about the baseline or raw check, stop and keep the log.
5. Run the approval command below. Review the profile, package, recovery build, source revision and all four displayed hashes before typing the confirmation you are shown. Approval is local to this folder and covers the listed L0 files.
6. Run the preparation command below. Expect four lines marked `written and verified`, followed by `DONE. Profile L0 is installed on the spare card`. Keep the preparation log. If anything fails or differs from the handoff, stop and keep the card in the PC for diagnosis.
7. In Windows, eject the spare card and wait until Windows says it is safe to remove. Insert it into the powered-off handheld.

```cmd
ATM7039S-BareMetal.cmd approve-l0 --package "%USERPROFILE%\Downloads\atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip"
ATM7039S-BareMetal.cmd prepare-part3 --profile L0 --package "%USERPROFILE%\Downloads\atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip"
```

## Run 1 · No-input control with the L0 card

Start filming the whole screen before powering on. Use 60 FPS if available. Power on normally, release POWER, and leave the buttons alone. Look for **RECOVERY STAGE**, profile **L0**, the recovery build in the approval request, `rcv-diag-2`, and a green `payload: zImage … CRC-32 verified` line. This confirms that the original boot chain loaded the composite and the stage accepted its descriptor and embedded kernel. The display should arm, count down from about 15 seconds and switch off without entering Linux. Keep filming until the screen has stayed dark for 30 seconds. If any of those checks fails, end the experiment and use the table below.

## Run 2 · One Linux boot

1. Confirm the handheld is off and USB is disconnected. Start a **new 60 FPS recording**, with the whole screen in frame, before powering on.
2. Power on normally and release POWER. Confirm profile **L0**, the expected recovery build and the green payload check. Wait until the bottom line says **ARMED**.
3. Press POWER **once** for about a quarter of a second and release. Leave all the buttons alone. Keep filming through shutdown and for 30 seconds after the display goes dark.

| Screen milestone | What it establishes |
| --- | --- |
| Confirmation accepted, then `R3: STARTING LINUX` | Recovery accepted the press and passed its launch checks. R3 is drawn immediately before the jump. |
| Linux text replaces the recovery screen | The kernel reached the framebuffer console. |
| `ATM7039S-USERSPACE-OK (CP9)` | Linux reached the initramfs and ran its `/init`. It identifies the shared userspace as `L0/L1`. |
| `ATM7039S-HEARTBEAT 1`, `2`, and `3` | Userspace stayed active. The reported `timer-irqs` should advance across beats, roughly ten seconds apart. |
| `CP11 TERMINATION` and the ten-second countdown | Userspace reached the shutdown routine and should show `backend: atm7039s`. It checks the bus, PMIC identity and POWER release before the reviewed shutdown sequence. |
| Screen goes dark and remains dark for 30 seconds | Capture this as the observed shutdown outcome and report any doubt about the power state. |

From CP9, expect about 40 seconds to the end of the countdown, plus any bounded release check. Film the values and messages. Leave L1 and L2 for a separate review.

## If anything differs

| What you see | What to do |
| --- | --- |
| No recovery screen from power-on | Keep filming. If the handheld appears on and the screen stays unchanged for two minutes, use the one recovery attempt below. If you cannot establish whether it is off, leave the card in and stop. |
| Wrong profile or build, failed payload check, `INPUT FAILURE`, or `LINUX LAUNCH REFUSED` | Film the message, allow any default shutdown to finish, and end the experiment. |
| Shutdown before confirmation or before the expected Linux milestones | Preserve the video and end the experiment. If the no-input control reached its expected shutdown, follow the Run 2 instructions. |
| R3 unchanged, black screen after R3, or Linux stops printing | Keep filming. If there is no change for two minutes, use the one recovery attempt below. |
| Kernel panic | Film the full error and last readable lines. Use the recovery procedure if the screen remains stalled. |
| CP9 or heartbeats without advancing timer interrupts | Film the timer counts. Allow shutdown to finish. If progress stops for two minutes, use the recovery procedure. End the experiment either way. |
| `SHUTDOWN FAILED - NOT RETRIED` | Photograph the full screen and values. Wait 30 seconds, then use the one recovery attempt. |
| Unexpected restart | Release POWER if held, film the recovery screen if it returns, and let it count down. End the experiment. |
| Unusual heat, swelling, smoke or burning smell | Stop immediately. Keep USB disconnected. Do not keep testing or handle a hot or visibly damaged device. |

**One hardware recovery attempt.** Preserve the photo or video first. With USB disconnected, hold POWER continuously for about ten seconds. Release as soon as the restart becomes apparent and in any case by **15 seconds**. If recovery returns, leave the buttons alone and let it count down and power off. Keep filming for 30 seconds after it goes dark. If the restart fails, recovery fails to return, or it shows another shutdown failure, stop. Leave the card in while the device is powered or its state is uncertain. Report what you saw before taking further action.

The two-minute threshold is a wall-clock observation window for a stalled boot, matching the R3 screen. The reset and recovery sequence was demonstrated from a deliberate CPU halt. Linux can leave the hardware in a different state.

## Restore Koriki

1. Once the handheld is off, return the spare card to the PC. From the same Command Prompt run `ATM7039S-BareMetal.cmd restore` and confirm the spare card’s drive letter. The tool checks all four original boot files, restores any that differ from verified backups, and runs the read-only raw boot check.
2. Check the log for `"result": "restored"`, four original boot-file checks and the raw checks all marked `PASS`. Stop on a warning or incomplete restore. Save both restore logs and the L0 preparation log under `baremetal\card-data`.
3. Eject the spare card in Windows. Boot Koriki normally and confirm it shuts down normally. Keep both videos, any failure photos and the logs. Record the last milestone, the time from confirmation, and the final power state.
