# Bare-metal display test: operator guide

**New: [bare-metal test suite](suite/README.md)** — one reviewed program, many tests chosen per session by a plan (option 5 of `ATM7039S-BareMetal.cmd`); offline-verified, not yet run on hardware.

**Current test: [diag-2 operator guide](diag/README.md)** (second-generation diagnostic, reviewed power-down, results ZIP). The `ATM7039S-BareMetal.cmd` menu now prepares diag-2 by default; the first payload stays available with `prepare --payload fb-diag`.

**Status: historical procedure, not authorized for reuse.** The first physical run on 2026-12-01 [displayed the expected pattern and restored the card successfully](physical/2026-12-01/README.md), but the 10-second power hold restarted the device instead of shutting it down. Do not repeat the test until a reviewed safe stop/recovery strategy is established. The instructions below are preserved as the original protocol, not current authorization.

The test swaps one file on the **spare** Koriki v1.0 card. It replaces `uImage`, the Linux kernel, with a 228-byte program we wrote ourselves. The handheld starts exactly as usual up to the moment it would start Linux. Our program then draws a test picture and waits. Linux never starts. Nothing is written to the card while the handheld is on.

Technical background: [reports/bare-metal-first-payload.md](../reports/bare-metal-first-payload.md).

## What you need

* The original RG35XX (2022–2023, ATM7039S). Not the Plus, H, SP or 2024 models.
* The **spare** microSD card, already flashed with Koriki v1.0 and checked in the earlier V3 session. **Never use the GarlicOS card or the original factory card.**
* A Windows computer with a card reader and Python. The ATM7039S lab already needs Python, so it is probably installed.
* The `bare-metal-payload` download from the pull request's GitHub Actions run, saved in your **Downloads** folder as `bare-metal-payload.zip`. You do not need to unzip it.
* A phone camera.
* Battery charged to about half or more. **No USB cable** during the test. **TF2 (second card slot) empty.**

## 1. Prepare the card (about 1 minute)

1. Put **only** the spare card in the computer's card reader.
2. Double-click **`ATM7039S-BareMetal.cmd`** in the project folder and choose **1 (Prepare)**.
3. The tool shows the card it found. Check that it is the reader you expect, then type the drive letter it asks for.
4. Windows asks **once** for administrator permission. That permission is only used to **read** the card's first 4 MiB, where the boot loader is, to check that it is untouched. Nothing is written there.
5. Wait for **`DONE. The card is prepared.`** Write down the last 8 characters of the **Log SHA-256** line.
6. Eject the card with "Safely Remove Hardware", then take it out.

The tool stops without writing anything if:

* the card is not clearly identified;
* any boot file differs from Koriki v1.0;
* the boot loader or its `SFVD` marker is wrong;
* the downloaded program is not the reviewed one.

## 2. Run the test (at most 2 minutes)

1. Put the card in **TF1**, the card slot the handheld normally boots from. Leave TF2 empty and connect no cable.
2. Start your phone's video recording, pointed at the screen.
3. Press the power button as usual.
4. Watch the screen for **up to 60 seconds**. The usual boot logo may show briefly. Within a few seconds after that, you should see the picture below.
5. Take a photo of the screen.
6. **Switch off:** hold the power button for about **10 seconds** until the screen goes dark. The usual Volume Up + Power shortcut will **not** work, because no operating system is running. The payload itself performs no storage writes. This is not a guarantee about the entire device or card. **The long-press method failed in the first physical run; do not use this historical protocol for another test.**

### Expected picture

![Expected test picture](expected-pattern.png)

* A thin white frame around the edge.
* A small white square in the **top-left** corner.
* Three vertical bands: **red** (left), **green** (middle) and **blue** (right).
* A black-and-white checkerboard in the middle.

## 3. What the result means

| You see | Meaning | Do |
|---|---|---|
| The picture above | Our own program ran on the handheld and drew on the screen. | Photo, switch off, restore. |
| The same layout, but red and blue swapped, or other colours wrong | Very likely ran. Only the colour order differs from what we expected. That is still a useful result. | Photo, switch off, restore. |
| Bands or squares that are stretched, shifted, repeated, partly drawn or mirrored. Is the white square in another corner? | Probably ran. The screen layout differs from our assumptions. | Photo or video, switch off, restore. |
| The normal boot logo stays and nothing changes for 60 s | Unclear. The program may not have run, or it ran and the screen ignored it. **This is not a failure verdict.** | Photo, switch off, restore. |
| A black or blank screen | Unclear. Something stopped earlier, or the screen turned off. | Photo, switch off, restore. |
| Restarts on its own (more than once), gets hot, shows charging behaviour, or does not switch off after a 10 s hold | **Stop.** | See below. |

**Stop conditions.**

* Do **not** switch it on again to "try once more".
* If it restarts by itself, hold power for 10 s and remove the card once it is off.
* If it will not switch off, put it on a hard, non-flammable surface. Leave it alone until the battery runs out, and check on it now and then. Do not open the device.
* Write down exactly what happened.

## 4. Restore the card (about 1 minute)

1. Put the spare card in the computer's card reader.
2. Double-click **`ATM7039S-BareMetal.cmd`** and choose **2 (Restore)**. Confirm the drive letter again.
3. Wait for **`DONE. /uImage is the original Koriki v1.0 file again (verified).`**
4. Eject the card.

The original `uImage` is backed up in `baremetal/card-data/backup/` on this computer. It was checked against the catalogue before the card was changed. Option **3 (Check)** shows whether the card currently holds the original or the test program.

## 5. Observation record (copy, fill in, send back)

```
Date / time:
Handheld: original RG35XX (ATM7039S), board revision if known:
Card: spare Koriki v1.0 card (never the GarlicOS or factory card)
Test program image SHA-256: 47afebfd94a2a8abef70a8729d383af97897c89938df7847ff34ae64bd1bb6f9
Preparation log file name and last 8 characters of its SHA-256:
Battery level before / cable connected? (should be: none) / TF2 empty? (should be: yes)
What the screen showed, in order, with rough times after pressing power:
Matches the expected picture? exact / colours differ / distorted / boot logo stayed / blank / other:
Where is the small white square? (top-left expected)
How long it was watched:
Photo / video file names:
Switched off with the 10 s power hold? yes / no — what happened:
Anything unexpected (restarts, heat, charging light, sounds):
Restore result (DONE line seen?), restore log file name:
```

Please also send the two JSON logs from `baremetal/card-data/`: `prepare-…json` and `restore-…json`. They record only the card's size and partition layout and the file hashes. They do not contain serial numbers.

Do not record this as a hardware result in the repository until the test has actually been done. An agent then adds the observation record together with your photos.
