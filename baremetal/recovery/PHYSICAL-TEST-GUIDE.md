# Recovery qualification RQ2 — automatic-shutdown check (rcv-diag-2) — step-by-step guide

**For the project owner only.** This image is **not approved** until you approve it yourself (step P4). Background: [investigation report](../../reports/pr12-intermittent-pmic-shutdown-investigation.md). The previous guide (image `r3-4fab1e8c876d1`) is kept as [PHYSICAL-TEST-GUIDE-rcv-diag-1.md](PHYSICAL-TEST-GUIDE-rcv-diag-1.md) for the record only.

## What this test is for

Last time, the first automatic shutdown stopped safely with a red **SHUTDOWN FAILED** screen (`SYS_CTL3 42A0>42A0`). The second try powered off. The cause is **not known yet**. The old screen could not tell several possible causes apart.

The new image (**diagnostics `rcv-diag-2`**) switches off in exactly the same way as before. Nothing about the switch-off itself was changed. If the switch-off fails again, the red screen now says *which* step failed, *how* it failed and what the controller reported. It also re-reads the register for 0.2 s to see whether the value changes late. It still never sends the final "power off" command after a failed step, and it never retries.

So this image is a **diagnostic revision, not a fix**. Three good shutdowns in a row are a useful first check, but they do not prove the problem is gone. A failure is not a disaster: it is exactly the evidence we need. Photograph it and stop.

| | Previous image | This image |
|---|---|---|
| Recovery build shown on screen | `r3-4fab1e8c876d1` | the `r3-…` value in `approval-request-rq.json` (`recovery_build`) |
| Diagnostics label (line "confirmation window 15 s …") | `rcv-diag-1` | `rcv-diag-2` |
| New grey line under it | — | `PMIC at start: SYS_CTL0 …  SYS_CTL1 …  SYS_CTL3 …  (read once)` |
| Normal end of the countdown | dark screen | dark screen (unchanged) |
| If the shutdown fails | short red screen | red screen with a `FAILURE:` line, a step table, transfer rows and a `re-read` line |

## Rules for the whole session

* Use the **spare** Koriki card only. Never the known-good card.
* **Unplug USB power.** Battery only. Check it before every attempt.
* Film the **whole screen** with the phone, starting **before** you switch on. Keep every video and photo.
* Never remove the card while the handheld is on.
* **Stop** (and keep the video) if anything unexpected happens: heat, repeated restarts, a screen not described here.
* Do not try L0, L1 or L2. Do not press POWER during Phase A.
* A dark screen alone does not prove the power is off. That is why you wait 30 s and check that it stays dark.

## Preparation on the Windows PC

| Step | Do this | You should see |
|---|---|---|
| P1 | Download the updated repository ZIP (link in the pull request) and extract it to a **new** folder. **Keep your old folder.** | a new folder containing `ATM7039S-BareMetal.cmd` |
| P2 | **Copy** (do not move) the folder `baremetal\card-data` from your **old** folder into the new folder's `baremetal` folder. It holds your only verified backup of the original Koriki boot files and the logs. | the new folder has `baremetal\card-data\backup\uImage.koriki-v1.0` |
| P3 | Download the artifact **atm7039s-recovery-qualification** from the GitHub Actions run linked in the pull request. Leave it as `atm7039s-recovery-qualification.zip` in **Downloads** (do not extract). Delete or rename any older `atm7039s-recovery-qualification*.zip` in Downloads first. | one ZIP in Downloads |
| P4 | Insert the spare card. Double-click `ATM7039S-BareMetal.cmd` in the **new** folder, choose **6** (approve). Check the recovery build and SHA-256 it shows against the pull request. If you agree, type the `APPROVE xxxxxxxx` text it asks for. | `APPROVED (on this computer only): profile R, uImage …` |
| P5 | Open a Command Prompt **in the new folder**: in Explorer, click the address bar, type `cmd`, press Enter. Then type `ATM7039S-BareMetal.cmd prepare-recovery` and press Enter. Type the drive letter of the spare card when asked. (Menu option **7** does the same, but last time it closed the window. Use the command.) | `[9/9] … DONE. Profile R is installed on the spare card` |
| P6 | Eject the card in Windows, then put it in the handheld. | — |

* If P5 says the card does not match the Koriki baseline, the previous recovery image is probably still on the card. Run `ATM7039S-BareMetal.cmd restore` first (or menu **2**), check it says restored, then repeat P5.
* If P4 or P5 says the image is **not the one named in the approval request**, the ZIP is from a different run. Download the one linked in the pull request. The tool refuses older images on purpose.
* Do not delete the old folder until Phase D has restored the card and Koriki starts normally.

## Phase A — automatic shutdown, 3 times (no button after start-up)

Do the steps below **three times**. Use the same way of starting each time: the handheld has been **off for at least 30 seconds** and you switch it on normally.

| Step | Do this | Expected |
|---|---|---|
| A1 | Check USB is unplugged. Write down the attempt number (1, 2 or 3) and how the handheld was switched off before (for example "powered off by the previous attempt"). | — |
| A2 | Start filming. Switch on (hold POWER ~3 s, release). | blue bar "RECOVERY STAGE"; the new recovery build; `diagnostics rcv-diag-2`; countdown from 15 |
| A3 | Do nothing. Make sure the grey `PMIC at start:` line is readable in the video (or take one photo of it). | green "ARMED" after about 1 s; the grey `CTL2` line at the bottom stays grey |
| A4 | Keep doing nothing. | at 0 s the screen goes dark (the magenta "POWER OFF" screen may be too fast to film) |
| A5 | Keep filming 30 s. | the screen stays dark |
| A6 | Wait at least 30 s before the next attempt. | — |

**Pass:** three attempts in a row reach A5. Then send the three videos (or the `PMIC at start` values and the times) and **wait for review before Phase B**.

### If an attempt shows the red SHUTDOWN FAILED screen

1. **Do not press anything.** The CPU is halted and sends nothing more to the power chip.
2. Photograph the **whole** screen sharply. Take 2–3 photos, including one close-up of the middle part (the rows starting `1 CTL0`, `2 CTL3`, `3 CTL1`, the rows starting `R 03` / `W 03`, and the `re-read` and `window:` lines). Keep filming 10 s.
3. Write down the attempt number and how the handheld was started.
4. **Stop Phase A.** Do not try confirmation, Linux or another attempt "to see if it works".
5. Switch the handheld off (see "If the shutdown fails" below).
6. Send the photos and the video.

### If the shutdown fails (the screen stays lit)

1. Unplug USB power if connected. Wait 30 s. Nothing will happen: the stage does not retry.
2. Hold POWER for about **10 s**. The power chip resets the handheld (about 8 s on this unit). The recovery stage starts again from the card.
3. Release POWER as soon as the recovery screen appears. Do not press again. Let the countdown run. At 0 s it tries to switch off **once**. Keep filming: this counts as one more recorded attempt.
4. If it goes dark and stays dark for 30 s, it is off. Go to Phase D (restore).
5. If the red screen appears again, photograph it. Then follow the last-resort procedure in [power-management-shutdown.md §7](../../reports/power-management-shutdown.md#7-recovery-when-the-power-down-fails): remove the card **while the red screen is shown** (the stage is halted), hold POWER about 12 s, and leave the handheld on a non-flammable surface. A dark screen at that point is **not** proof that it is off. Check that it is not warm, and report it.

## Phase B — one controlled press (only after Phase A passed and was reviewed)

This checks the earlier button fix (`SYS_CTL2` bit 2), which has **not** been tested on the device yet.

| Step | Do this |
|---|---|
| B1 | Start filming. Switch on (hold ~3 s, release) |
| B2 | Wait until the bottom line says green **ARMED** |
| B3 | Press POWER **once, briefly** (about a quarter of a second) and release |
| B4 | Do nothing more. Keep filming for 30 s |

| Result | Meaning | Next |
|---|---|---|
| **Orange "INERT HALT"** with two cyan "evidence" lines and a small table | Confirmation works. Photograph it. Note `rose`, `old-mask rejects`, `read err`, `cfg chg` and the press/release values on the cyan lines. | Phase C |
| **Red "INPUT FAILURE"** (any reason) | named on screen | it powers off after ~3 s; photograph; stop |
| Countdown continues, `bounces` or `too long` went up | the press was too short or too long | let it power off at 0 s; you may repeat Phase B **once** |
| Red **SHUTDOWN FAILED** | the shutdown problem again | photograph; stop; follow "If the shutdown fails" |
| **Black screen with no red or orange screen first** (check the video frame by frame) | not caught by the software | **stop**; keep the video; do not repeat |

## Phase C — simulated hang recovery (only after INERT HALT in Phase B)

| Step | Do this | Expected |
|---|---|---|
| C1 | With INERT HALT on screen, hold POWER for about **10 s** | the handheld restarts by itself (about 8 s), the recovery screen appears again |
| C2 | Keep holding a moment after the recovery screen appears | bottom line: "POWER key HELD – release it first (not armed)"; **never** "INERT HALT" |
| C3 | Release POWER. Do nothing | "arming…", then ARMED; nothing else happens |
| C4 | Wait | at 0 s the screen goes dark and stays dark for 30 s |
| C5 | Switch on normally (hold ~3 s) | the recovery screen appears (the card is still the test card); let it power off again |

**Pass:** all five. If the handheld does not restart in C1, release after 15 s and photograph; stop.

## Phase D — restore

| Step | Do this | Expected |
|---|---|---|
| D1 | With the handheld off (dark for 30 s), take the card out and insert it in the PC | — |
| D2 | `ATM7039S-BareMetal.cmd restore` (or menu **2**), confirm the drive letter | "restored … raw boot region unchanged" |
| D3 | Put the card back and switch on | normal Koriki start |

## Information that helps (about the previous session, if you remember)

These answers help explain the earlier failure. "Don't know" is a fine answer.

1. Before the **failed** first attempt: how had the handheld been switched off, and for how long? (For example: Koriki shut down normally, or a long POWER hold, or the previous test.)
2. After the red screen: what did you do to get it off or restart it? (Hold POWER ~10 s? Did the recovery screen come back by itself?)
3. Was the **successful** second attempt a fresh switch-on by you, or the automatic restart after holding POWER?
4. Was USB connected at any time?
5. Only if clearly readable on your photo: the `SYS_CTL0 ….>….` values and the `SADDR / CTL0 / CTL1` line of the old red screen.

## After the session

For each attempt, write down: pass or fail, the `PMIC at start` values, what was on screen, and the times in the video. Keep the videos and photos. Nothing on the card or the handheld stores the diagnostics: the screen is the only record.
