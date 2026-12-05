# Graphical D-pad tester verification

**L0-INPUT-GFX** adds a graphical PID 1 using the inherited 640×480 framebuffer and the L0-INPUT event parser. The [original text control](../../../baremetal/recovery/L0-INPUT-PHYSICAL-TEST-GUIDE.md) remains the first owner trial. [Graphical owner guide](../../../baremetal/recovery/L0-INPUT-GFX-PHYSICAL-TEST-GUIDE.md)

## Display and access

The process checks the fixed simplefb geometry and format, maps only the display surface through `/dev/fb0` and takes the active VT into `KD_GRAPHICS` to stop console drawing. It writes opaque pixels to that surface. The Linux payload adds no display-engine register access, pin configuration, MMC or Linux-side shutdown. It reuses the original DT, kernel input path and L0 stage. If the framebuffer or VT acquisition fails, PID 1 prints the boundary on the text console and waits for POWER. The 60-second window freezes its final screen and counts while PID 1 waits. The POWER reset/recovery exit is intentionally the same as the text control.

Tiles show a color and a written state, with press and release totals. A resync temporarily marks state unknown if the parser is still discarding events. After `EVIOCGKEY`, measured counts remain visible and any loss is labeled; the snapshot cannot recreate discarded edges.

## Verification

The [Koriki module witness](https://github.com/CigThePig/ATM7039S/blob/c2f1f28fe77e197bee2ae7c068673080a0f35a43/adb_research/computational/dpad.md#independent-expectation) independently binds the active-low GPIO and EV_KEY identities. The expected plateaus come from the commanded pin sequence, with a separate Up/Down/Left/Right mapping. The check launches the **ARM /init extracted from the packaged ramdisk** and uses the candidate GPIO and framebuffer declarations where applicable.

| Boundary | Offline check |
| --- | --- |
| Target kernel, DT and package | Resolved Kconfig allowlist and linked GPIO callbacks, semantic DT delta, initramfs and boot placement. Source and layout validation use the packaged target kernel and DT. |
| Parser | Existing ARM fixture covers partial and batched events, repeats, queue loss, discarded events and held-state resynchronization. The guest's normal path observes zero loss. |
| ARM evdev and pixels | The generic QEMU virt kernel runs the GPIO driver, polled keys, input core, evdev, ARM wait, VT, simplefb, fbdev mmap and the packaged renderer. QEMU supplies RAM in place of the GPIO registers and the display surface, with a generic CPU, GIC, timer and serial console. The test reads tile colors and decodes label, state and counts from written pixels. The guest uses a substitute kernel and DT, while the candidate's actual initramfs is retained. |
| Sequence | Initial all released; four taps; Up held for 600 ms without a new edge; Up+Right held; Up released while Right remained held; all released; final screen and counts after the full window. Final Up/Right each 2 press and 2 release, Down/Left each 1 press and 1 release, zero repeats and loss. |
| Wrong mapping | Change only the guest DT's Up and Right codes. First C22 low should yield `EV_KEY(544,1)` and light Up. It yielded `EV_KEY(547,1)` and lit Right with a press count of 1 while Up stayed at 0. The check requires this precise mismatch. |

Run the same workflow locally with the existing pinned Linux source and Part 3 tools.

```sh
python linux/part3/input/build.py --out build/l0-input-gfx --graphical
python linux/part3/input/tests/guest.py --build build/l0-input-gfx --graphical
```

## Published artifact

`p3-input-gfx-3205875a908bb` · Source `d681266e7282d1d649729bfcc1e0256cf8672188` · [GitHub check](https://github.com/CigThePig/ATM7039S/actions/runs/47573738045/job/145842223796) · [Exact download](https://github.com/CigThePig/ATM7039S/actions/runs/47573738045/artifacts/15955556869) · [SHA-256 request](../../../baremetal/recovery/approval-request-l0-input-gfx.json)

The downloaded ZIP matched GitHub's SHA-256 digest. The four boot-file sizes and hashes, source inputs, layout and legacy image CRCs verified. The packaged /init hash matched the executable used in the two guest runs. A local rerun loaded the downloaded initramfs with a separately built generic ARM kernel and reproduced all observed edges, decoded tiles and the swap-control result. Its kernel and recovery payload are byte-identical to the original text control, as are its DTB and uEnv. The uImage header names the graphical profile and the ramdisk has its own identity. An exact-archive host simulation installed, restored and collected evidence using copied release files and the pinned raw boot prefix. [Recorded results and swap control](../../../evidence/linux/part3-dpad-graphical.json)

Physical evidence is still needed for pad mux/bias, correspondence of physical directions to events, whether this D-pad can maintain both directions through the partial release, actual panel output, and POWER exit with verified spare-card restoration. The guest exercises pixel output through fbdev; the inherited physical scanout engine and recovery stage do not execute in that guest.
