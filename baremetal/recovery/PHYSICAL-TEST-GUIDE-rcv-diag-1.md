# [SUPERSEDED] Recovery qualification, corrective attempt (RQ, rcv-diag-1) — step-by-step guide

> **Historical.** This guide belongs to the image `r3-4fab1e8c876d1` (uImage `49f113eb…`), which was run on 2026-12-02 (OBS-005: the first no-input control stopped at `SYS_CTL3 write/verify failed`). Do **not** use it for new tests. The current guide is [PHYSICAL-TEST-GUIDE.md](PHYSICAL-TEST-GUIDE.md).

**For the project owner only.** This image is **not approved** until you approve it yourself (step P4). Background: [investigation report](../../reports/pr12-physical-recovery-confirmation-investigation.md).

## What is different from the image you tested

| | Tested image (experiment A) | New image (this guide) |
|---|---|---|
| Recovery build shown on screen | `r3-072b7b9f1b82a` | the `r3-…` value in `approval-request-rq.json` (`recovery_build`) |
| Diagnostics label (line "confirmation window 15 s …") | none | `diagnostics rcv-diag-1` |
| Bottom of the countdown screen | 1 grey counter line | 2 lines: counters **and** a `CTL2 …` line |
| What a brief press should do | went black (failure) | orange **INERT HALT** with cyan "evidence" lines |
| If input fails | black almost at once | red **INPUT FAILURE** screen for about 3 s, then power-off |
| Linux | none | none (profile R never contains Linux) |

The likely cause of the black screen was found offline: the power button sets a "key pressed" flag in the PMIC register that the old image wrongly treated as a setting that must never change, so it switched itself off. The new image ignores only that documented flag (and two related ones) and shows the exact values on screen. **This is still unconfirmed on the device.** The test below confirms or rejects it.

## Rules for the whole session

* Use the **spare** Koriki card only. Never the known-good card.
* **Unplug USB power.** Battery only.
* Film the **whole screen** with the phone, starting **before** you switch on. Keep every video.
* Never remove the card while the handheld is on.
* **Stop** (and keep the video) if anything unexpected happens: heat, repeated restarts, a screen not described here.
* Do not try L0, L1 or L2.

## Preparation on the Windows PC

| Step | Do this | You should see |
|---|---|---|
| P1 | Download the updated repository ZIP from the pull request and extract it to a **new** folder | a folder containing `ATM7039S-BareMetal.cmd` |
| P2 | Copy the folder `baremetal\card-data` from your **old** extracted folder into the new folder's `baremetal` folder (it holds your verified backups and logs) | `baremetal\card-data\backup\uImage.koriki-v1.0` exists in the new folder |
| P3 | Download the artifact **atm7039s-recovery-qualification** from the GitHub Actions run linked in the pull request. Leave it as `atm7039s-recovery-qualification.zip` in **Downloads** (do not extract) | the ZIP in Downloads |
| P4 | Insert the spare card. Double-click `ATM7039S-BareMetal.cmd`, choose **6** (approve). Read the identity it shows. If you agree, type the `APPROVE xxxxxxxx` text it asks for | `APPROVED (on this computer only): profile R, uImage …` |
| P5 | Double-click `ATM7039S-BareMetal.cmd` again, choose **7** (prepare). Type the drive letter of the spare card when asked | `[9/9] … DONE. Profile R is installed on the spare card` |
| P6 | Eject the card in Windows, then put it in the handheld | — |

If P5 says the card does not match the Koriki baseline, the old recovery image is probably still on it: choose **2** (restore) first, then repeat P5. If P4 says the image is not the one in the request, the ZIP is from a different run: download the one linked in the pull request.

## Phase A — control (no button after start-up)

| Step | Do this | Expected |
|---|---|---|
| A1 | Start filming. Switch on (hold POWER ~3 s, release) | blue bar "RECOVERY STAGE"; your new recovery build; `diagnostics rcv-diag-1`; countdown from 15 |
| A2 | Do nothing | green "ARMED" after about 1 s; the `CTL2` line stays grey (no orange) |
| A3 | Keep doing nothing | at 0 s the screen goes dark (magenta "POWER OFF" may flash too fast to film). It stays dark for 30 s |

**Pass:** all three. **If A1–A3 fail: stop.**

## Phase B — one controlled press (the question this test answers)

| Step | Do this |
|---|---|
| B1 | Start filming. Switch on (hold ~3 s, release) |
| B2 | Wait until the bottom line says green **ARMED** |
| B3 | Press POWER **once, briefly** (about a quarter of a second) and release |
| B4 | Do nothing more. Keep filming for 30 s |

What you see decides what happened. Photograph the screen in every case.

| Result | Meaning | Next |
|---|---|---|
| **Orange "INERT HALT"** with two cyan "evidence" lines and a small table | Confirmation works. Note the `rose` value on the second cyan line: `rose` containing `4` (e.g. `4004`, `0004`) and `old-mask rejects` above 0 **confirm the cause** | go to Phase C |
| **Red "INPUT FAILURE"**, `REASON: PMIC read failure` | the PMIC read itself failed while the button was used (a different cause) | the screen stays ~3 s, then powers off. Stop; send the photo/video |
| **Red "INPUT FAILURE"**, `REASON: unexpected SYS_CTL2 configuration change` | another register bit changed. The `diff` value says which | stops after ~3 s. Stop; send the photo/video |
| Red "INPUT FAILURE" with another reason | as named on screen | stop; send |
| Countdown continues, `bounces` or `too long` went up | the press was too short or too long | let it power off at 0 s; you may repeat Phase B **once** |
| **Black screen with no red or orange screen first** (check the video frame by frame) | not caught by the software: possibly the PMIC itself, or something unknown | **stop**; keep the video; do not repeat |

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
| D1 | With the handheld off, take the card out and insert it in the PC | — |
| D2 | `ATM7039S-BareMetal.cmd` → **2** (restore), confirm the drive letter | "restored … raw boot region unchanged" |
| D3 | Put the card back and switch on | normal Koriki start |

## After the session

Write down for each phase: pass/fail, what was on screen, and the times in the video. Keep the videos and photos. Nothing on the card or the handheld stores the diagnostics: the screen is the only record.
