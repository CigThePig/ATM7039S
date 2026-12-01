# diag-2 physical test: operator guide

**Status: physically demonstrated on one original RG35XX on 2026-12-01 (tested revision `dd14f9981f470609bd30af4eef562f5abfc003f3`, build `d2-7433e5718b802`). The current source includes review fixes (I2C clock gate checked before any controller access; progress on a visible row) and builds as `d2-71e9623a67935`. That build passed reference rebuild, emulation and a firmware-backed handoff replay, but it has **not** run on hardware; any run needs separate physical approval.** See [physical closeout](../physical/2026-12-01/diag2-results.md). Any repeat requires separate owner approval. The result does not qualify arbitrary MMIO, powered card removal or other board variants. Technical background: [reports/bare-metal-diagnostic-runtime.md](../../reports/bare-metal-diagnostic-runtime.md) and [reports/power-management-shutdown.md](../../reports/power-management-shutdown.md).

The test replaces one file (`/uImage`) on the **spare** Koriki v1.0 card with our diagnostic program. The handheld starts as usual. Instead of Linux, our program reads hardware settings (read only), shows them on screen, shows them again as QR codes for your phone to film, and then switches the handheld off. Nothing is written to the card while the handheld is on.

## What you need

* The original RG35XX (2022–2023, ATM7039S) and the **spare** Koriki v1.0 card used in the first test. **Never the GarlicOS card or the factory card.**
* The Windows computer with the project folder and Python (as for the first test).
* The download **`bare-metal-diag2`** from the pull request's latest GitHub Actions run, saved in **Downloads** as `bare-metal-diag2.zip` (do not unzip).
* A phone that can record video, and a stand or a steady hand.
* Battery at least half charged. **No USB cable.** **TF2 empty.**
* About 15 minutes.

## 1. Prepare the card (2 minutes)

1. Put **only** the spare card in the card reader.
2. Double-click **`ATM7039S-BareMetal.cmd`**, choose **1**.
3. Check the card shown, type the drive letter it asks for.
4. Windows asks **once** for administrator permission (only to **read** the boot area).
5. Wait for **`DONE. The card is prepared.`** Eject the card ("Safely Remove Hardware").

The tool stops without writing if the card or its boot files are not exactly the expected Koriki v1.0, or if the download is not the reviewed program.

## 2. Run the test (about 6 minutes)

1. Put the card in **TF1**. No cable. Phone on a stand about 20 cm in front of the screen, the **whole screen** in view, no strong lamp reflection.
2. **Start the video**, then press power as usual.
3. What you will see, in order:

| Time (approx.) | Screen | You do |
|---|---|---|
| 0–2 s | Koriki backdrop | keep filming |
| ~2 s | Black screen, yellow bar **CAPTURE IN PROGRESS – stage A**, title **ATM7039S DIAG-2** | keep filming |
| ~0.5–2 min | Blue bar **CHECKPOINT A: FILM THESE QR FRAMES**, one QR code after another with **FRAME n/N** | keep filming, keep still |
| next | Yellow bar **stage B**, then green/orange bar **CAPTURE COMPLETE** with three text pages (1/3, 2/3, 3/3), ~7 s each | also take a **photo** of each page |
| next | Blue bar **EXPORT: FILM ALL QR FRAMES**, three rounds (cycle 1/3 … 3/3) | keep filming |
| last | Cyan **Power-off in 10 s** countdown, then magenta **SHUTDOWN** | keep filming |
| end | The screen goes **completely dark** within about 1 s | film 30 s more, then stop |

4. Do **not** press any button during the test. Total time is an **estimate of 4–8 minutes**: about 3 minutes of timed screens plus roughly 0.7 billion instructions of computation (counted in emulation), which run slowly because the boot loader leaves the caches off. The real speed has never been measured; only the stall rule in §3 matters.

## 3. Stop conditions

Stop and write down what happened if any of these occurs:

* the device restarts on its own (Koriki backdrop appears again);
* the screen stays on the Koriki backdrop, or stays black with no yellow bar, for 2 minutes;
* the same screen stays unchanged for more than 5 minutes (a stall);
* red bar **FAILED** or **SHUTDOWN FAILED**;
* the device gets warm to the touch, a charging light comes on, or anything smells or sounds unusual.

What to do then:

* **Red `SHUTDOWN FAILED`**: the program has stopped and will not retry. Photograph the screen. Remove the card **while this screen is shown**. Hold power about 12 s. If anything lights up again, hold power about 12 s once more. Leave it on a hard, non-flammable surface. A dark screen here does not prove the device is off; check later that it is cool.
* **Any other stop**: hold power about 12 s (this restarts the handheld, it does not switch it off: see the power report). If it shows our program again, let it run to the end; it will try to switch off once. If it restarts again and again, remove the card while our program's screen is shown, then hold power 12 s.
* Never open the device. Do not try "once more" before sending the results.

## 4. Confirm it was really off (1 minute)

After the card is restored (step 5), put it back in TF1 and power on normally (hold ~3 s). Koriki should start normally. Write down whether it did.

## 5. Restore the card (2 minutes)

1. Take the card out of the handheld **only when the screen is dark** (or as described in §3). Put it in the reader.
2. Double-click **`ATM7039S-BareMetal.cmd`**, choose **2**, confirm the drive letter. Windows asks once more for permission to **read** the boot area: this checks that the boot loader was not touched during the test.
3. Wait for **`DONE. /uImage is the original Koriki v1.0 file again (verified).`** Report any **WARNING** line.

## 6. Results (5 minutes)

1. Copy the video(s) and photos from the phone into **Downloads\ATM7039S-diag2-media** (create the folder).
2. Copy `baremetal/diag/OBSERVATION-RECORD.txt` into that folder as `observation.txt` and fill it in.
3. Double-click **`ATM7039S-BareMetal.cmd`**, choose **4**. The first time it installs the decoder (about 100 MB, no administrator rights).
4. It shows scan progress (per-file percentage if frame count is known, otherwise an activity counter), elapsed time and recovered QR frames, then prints whether the capture was **verified** and writes **`Downloads\ATM7039S-diag2-results-<date>.zip`**.
5. Send that ZIP. Keep the videos; send them too if the ZIP says the capture was not verified or frames were missing.

The ZIP contains the preparation and restore logs, the verified capture, the decode and comparison reports, your observation record and the build identity. It does not contain serial numbers or your Windows user folder names.
