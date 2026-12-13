# OpenOyster L0-MEDIA (PR #17 corrective execution candidate, not validated)

**OBS-019 (PR #16 build `p3-system-f9521691ab4f2`): FAIL at visible Linux handoff.** Do not reuse that package. PR #17 identifies the cause and corrects it (below); the corrected build is issued to the owner as an execution candidate. Nothing about the correction is physically confirmed until that session. See the [physical record](../../../baremetal/physical/2026-12-12-openoyster/README.md).

L0-MEDIA is [L0-USB](../usb/README.md) (L0-SYSTEM plus USB device mode and the read-only `oyster-link` server, OBS-018 PASS) with audio playback, a driver-owned double-buffered framebuffer and the first standard multimedia workloads. PR #17 moved it onto L0-USB so that a MEDIA run can be collected over USB even if the screen shows nothing. CPU0, read-only card and PMIC (except the audio block), no networking. `build_media.py` checks that the device tree differs from L0-USB only by the model string and the audio node, which must equal the reviewed L0-PERIPH node apart from `status`.

## OBS-019 cause and correction (PR #17)

The tested kernel froze the screen at `R3: STARTING LINUX` with no console and no launcher. Memory layout and the audio probe were checked and ruled out (the inflated image ends below the stage area; audio waits are bounded). The cause is the framebuffer order:

1. `atm7039s-display.o` is linked before `simplefb`, and both are `device_initcall`s, so the 0012 page-flip framebuffer registered first and became **fb0**.
2. fbcon takes over only fb0 (`con2fb_map_boot` default 0). Its takeover opens the framebuffer, which the flip driver refuses outside an owning file, so fbcon bound nothing: no kernel text on the screen.
3. `register_framebuffer()` returned that fbcon error *after* fb0 was already registered. The driver treated it as a registration failure and freed the `fb_info` and its DMA pages while fb0 still pointed to them. The launcher then opens `/dev/fb0` (`oyster.c`) on freed memory. On the handheld the following commit latches, so the flip driver's state is gone mid-operation; either way no launcher appears.

[0013](../../part3/native/0013-linux-atm7039s-display-console-order.patch) fixes both parts in the driver, without changing the console, delays or kernel messages. Probe defers until the console framebuffer (`actions,framebuffer`) is bound, records its node, and registers the page-flip framebuffer only after it (refusing if the console is not fb0). If registration reports an error after the framebuffer was registered, it unregisters before freeing. The console and launcher stay on the inherited buffer, as the PR #16 design intended.

[tests/media_emulation.py](tests/media_emulation.py) boots the **target** zImage (not a guest build) on QEMU vexpress-a9 with the display registers on RAM pages and a nolibc [`/init`](tests/media_init.c) that reports fb order, console binding and the driver `state`. Against the tested PR #16 kernel (rebuilt byte-identically, zImage `78bd31d6…`) its `--expect-defect` mode reproduces the fault: fb0 = `atm7039s-flip`, fbcon unbound, no text, fb0 still registered after the driver released it, and the kernel's own `framebuffer_release` refcount warning ([log](evidence/obs019-tested-kernel/kernel-log.txt)). The corrected kernel passes all nine checks ([result](evidence/pr17-corrected-kernel/result.json); local build `0e5e8549…`, the CI step reruns it on every build). This is generic ARM emulation, not hardware validation: it proves the registration order and error path, not the ATM7039S display engine.

Why PR #16 missed it: the peripheral emulation keeps `simple-framebuffer` disabled and has no flip driver; the generic guest uses a different kernel and tree; `lifecycle.c` exercises individual functions. None ran the target kernel's probe and registration order. The CI step closes that gap.

| Part | What it is |
| --- | --- |
| Kernel | L0-USB, plus [0007](../../part3/native/0007-linux-atm7039s-audio.patch) I2S0 + ATC2603C ASoC driver and [0011](../../part3/native/0011-linux-atm7039s-audio-playback.patch) playback lifecycle; [0009](../../part3/native/0009-linux-atm7039s-display.patch) display adoption, [0012](../../part3/native/0012-linux-atm7039s-display-flip.patch) pixel-clock readback and page-flip framebuffer, [0013](../../part3/native/0013-linux-atm7039s-display-console-order.patch) console order; ALSA, uinput ([media.config](media.config), merged after `usb.config`) |
| Tree | [atm7039s-rg35xx-l0-media.dts](atm7039s-rg35xx-l0-media.dts): L0-USB plus the audio node (I2S0 window, GPIO/MFP window, DMA request 7 → `tx`) |
| Userspace | alsa-utils (`aplay`, `amixer`, `speaker-test`), SDL 1.2 (fbcon), LTris, LBreakout2, fb-test-app; [oyster-media](../oyster/oyster-media), [oyster-tone](../oyster/oyster-tone.c), [oyster-fbflip](../oyster/oyster-fbflip.c), [oyster-padkeys](../oyster/oyster-padkeys.c) |
| Launcher | [apps/](apps/): audio checks (speaker, headphones), audio/display report, page flip, two games |

## Audio

The 0007 driver follows the vendor 3.10 ATC2603C path: audio block reset and pad enable, DAC/PA power-up with the CPU-fed anti-pop ramp (once, at probe), AUDIOPLL at the vendor rates (49.152 MHz for 48 kHz, 45.1584 MHz for 44.1 kHz), I2S0 TX on owl-dma request 7 through the generic dmaengine PCM. 0011 adds what playback needs to start and stop cleanly:

- **Amplifier.** GPIOB8 (GPIO40) is an active-low enable: the vendor board tree has `speaker_en_gpios = <&gpio 40 1>`, the vendor codec writes 1 to silence it, and the OBS-003 handoff snapshot shows it undriven. The driver enables it only while a stream runs, the *Speaker Playback Switch* is on (default off) and no headphone is detected. It is switched off before the transmitter stops, at `hw_free`, removal and shutdown.
- **Headphone detection.** GPIOA28 high = inserted (vendor link driver), polled every 250 ms while playing; read-only *Headphone Jack* control.
- **Transmitter ownership.** The DAI `trigger` starts and stops I2S TX (MMIO only, atomic); clocks change only with the transmitter stopped. Stop order is the ASoC default (DAI, then DMA). Codec power-up and PCM prepare propagate PMIC failures. `hw_free` forces the amplifier and TX off and attempts both PMIC mute and DAC disable.
- **Volume.** *DAC Playback Volume* and *PA Playback Volume*; the checks use PA 24/63 and -30 dBFS tones (`oyster-tone` refuses louder than -12 dBFS).

`oyster-media audio speaker|headphone` runs: card present; PA power-up result; tones at 48 kHz (440 Hz) and 44.1 kHz (660 Hz) with `aplay` and the expected duration window; three repeats; a stream interrupted with SIGTERM (the PCM must close and the amplifier turn off); one more stream afterwards; starts = stops and amplifier off at the end; no audio errors in the kernel log. The driver's `state` file (clocks, rates, amplifier and jack transitions, initial GPIO values) is printed with the results.

Not done: capture, the internal microphone, the PMIC audio IRQ, jack interrupts, any power-off of the audio block, sample rates other than 44.1/48 kHz.

## Display

**OBS-014 timing discrepancy, resolved offline.** The suite expected 17,720 µs per frame from the device tree's 20 MHz pixel clock; the handheld measured 16,534/16,545 µs. The OBS-003 handoff registers give the real clock: `CMU_LCDCLK = 0x1103` selects DEV_CLK (DEVPLL 600 MHz) /7 /4 = 21.428571 MHz, which with the programmed 706 × 502 total gives 16,539 µs. 20 MHz is not reachable from that divider. The porches were also swapped (fbdev convention: TIM1/TIM2 bits 19:10 front porch, 9:0 back porch). The adopted mode was right; only the expectation was wrong. The shared L0-PERIPH/SYSTEM/USB/MEDIA tree now has the measured values, and the driver reads the pixel clock back from the CMU (`pixclk_hz`, `register_period_us` in its `state`) so the handheld can confirm it. The display mode itself is not reprogrammed.

**Presentation path.** 0012 adds `/dev/fb1` ("atm7039s-flip"): 640 × 480 visible, 960 lines virtual, 32 bpp, two driver-owned pages in one coherent allocation. One open file can own scan-out at a time, including any mappings that retain it. Opening it takes over scan-out (DE_OVL_BA0 with the frame-start latch); `FBIOPAN_DISPLAY` flips; `FBIO_WAITFORVSYNC` waits for the latch to clear (100 ms timeout, counted). Final release of that file restores the inherited buffer. The flip driver is built into the static device tree profile with driver unbinding suppressed. If the restore cannot be confirmed the pages stay allocated. fbcon never binds to it, and the inherited `/dev/fb0` stays the console and launcher fallback. The manual flip and measurement sysfs controls refuse while fb1 owns the display.

A minimal DRM/KMS driver was considered and deferred: SDL 1.2 and fbdev tools need nothing more, and SDL 2's KMS backend needs GBM/EGL, which needs the PowerVR stack (out of scope).

Open: whether the display engine applies per-pixel alpha to this layer. SDL writes alpha 0; if games are invisible on the handheld while the flip test (alpha 0xff) is visible, alpha handling is a candidate explanation.

## Workloads

SDL 1.2 sees the gamepad as a joystick only, and these games want keys. `oyster-padkeys` reads the gamepad and creates a uinput keyboard (D-pad → arrows, A → Enter, B → Esc, X → Space, Y → Ctrl, Start → Enter, Select → Esc, L1/R1 → Page Up/Down, L2 → Tab, R2 → Backspace). The launcher now starts each program in its own session and process group, so L1+R1 stops the game and its helper together (a background group of the console session would be stopped by job control when it writes to the console). The games run from the card's read-only development filesystem.

No emulator is included: the candidates need SDL 2 or C++ toolchains, which are not in the pinned userspace.

## Evidence

| Class | What | Result |
| --- | --- | --- |
| Build | Config/symbol/string checks, DT diff from L0-USB, resource review (GPIO/MFP sharing with the gamepad), initramfs split and budget, ABI of every ELF | see `system-checks.json` |
| Synthetic | [tests/test_media_profile.py](../../../tests/test_media_profile.py): script policy (levels, speaker off on every exit path), tone clamp, launcher process groups, amplifier polarity against board tree and snapshot, display timing against the OBS-003 registers and OBS-014 measurement, DT negative controls, host-built helpers, operator refusal/install/restore | PASS |
| Target-kernel emulation | [media_emulation.py](tests/media_emulation.py): fb order, fbcon binding, console text and fb error path of the target zImage (OBS-019 regression; negative control on the PR #16 kernel) | PASS (CI `media-emulation/result.json`) |
| Guest emulation | [system_guest.py](../tests/system_guest.py) `--profile L0-MEDIA` (QEMU virt with an ES1370 PCI sound card recorded to WAV): every L0-SYSTEM trial plus `oyster-media audio` with the real aplay/amixer and an analysis of the recording (tone durations at 440/660/330 Hz, level about -30 dBFS), LTris started through `oyster-padkeys` on the guest framebuffer and stopped, and `oyster-fbflip` refusing a single-buffered framebuffer | see CI `guest/result.json` |
| Physical | OBS-019 (PR #16 build): FAIL at handoff. PR #17 build: not yet run | pending owner session |

The emulation exercises userspace, ALSA and SDL, not the ATM7039S I2S, DMA routing, PMIC, amplifier or display engine. The driver-specific checks (`pa-up`, `shutdown`) report N/A there.

## Reproduction

```sh
python linux/system/build_userspace.py --out build/userspace
python linux/system/media/build_media.py --userspace build/userspace --out build/system-media \
  --oracle research/adb/computational/gamepad-v1.json \
  --predictions research/adb/computational/evidence/tf1-datapath.json
ATM7039S_MEDIA_OUTPUT=build/system-media python -m unittest tests.test_media_profile
python linux/system/media/tests/media_emulation.py --kernel build/system-media/kernel-system \
  --linux-src build/system-media/linux-src --out build/system-media/media-emulation
python linux/system/tests/system_guest.py --profile L0-MEDIA --zip build/system-media/ATM7039S-OPENOYSTER-MEDIA.zip \
  --oracle research/adb/computational/gamepad-v1.json \
  --kernel build/system-media/kernel-guest-system/arch/arm/boot/zImage --out build/system-media/guest
```

`approval-request-l0-media.json` is generated inactive; the consolidated package carries it for the owner. The physical session is in [the Part 3 guide](../../../baremetal/recovery/OPENOYSTER-PART3-PHYSICAL-TEST-GUIDE.md).

## OpenOyster Home

Launch **Applications → OpenOyster Home** after checking the normal launcher. The two included puzzles, type, illustrations and menus live in the MEDIA initramfs. [Controls, Windows preview and tests](../oyster/home/README.md). Home uses the inherited simplefb only. The launcher owns the VT and supervises one workload at a time, including when Home requests an existing tool or SDL game. No changes to driver initialization or the profile boot sequence.
