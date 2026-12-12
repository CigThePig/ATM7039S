# OpenOyster L0-MEDIA (candidate, not approved for physical execution)

**Physical update (OBS-019): FAIL at visible Linux handoff.** Playback and page flipping are blocked; do not install the failed candidate. New consolidated operator packages omit MEDIA and its installable request. Offline implementation/build retained for corrective development.
See [physical record](../../../baremetal/physical/2026-12-12-openoyster/README.md). Historical pre-test text below is retained for provenance.

L0-MEDIA is [L0-SYSTEM](../README.md) with audio playback, a driver-owned double-buffered framebuffer and the first standard multimedia workloads. Everything else is L0-SYSTEM unchanged: CPU0, read-only card and PMIC (except the audio block), no USB, no networking. `build_media.py` checks that the device tree differs from L0-SYSTEM only by the model string and the audio node, which must equal the reviewed L0-PERIPH node apart from `status`. **It has not run on the handheld.**

| Part | What it is |
| --- | --- |
| Kernel | [0007](../../part3/native/0007-linux-atm7039s-audio.patch) I2S0 + ATC2603C ASoC driver and [0011](../../part3/native/0011-linux-atm7039s-audio-playback.patch) playback lifecycle; [0009](../../part3/native/0009-linux-atm7039s-display.patch) display adoption and [0012](../../part3/native/0012-linux-atm7039s-display-flip.patch) pixel-clock readback and page-flip framebuffer; ALSA, uinput ([media.config](media.config)) |
| Tree | [atm7039s-rg35xx-l0-media.dts](atm7039s-rg35xx-l0-media.dts): L0-SYSTEM plus the audio node (I2S0 window, GPIO/MFP window, DMA request 7 → `tx`) |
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
| Build | Config/symbol/string checks, DT diff from L0-SYSTEM, resource review (GPIO/MFP sharing with the gamepad), initramfs split and budget, ABI of every ELF | see `system-checks.json` |
| Synthetic | [tests/test_media_profile.py](../../../tests/test_media_profile.py): script policy (levels, speaker off on every exit path), tone clamp, launcher process groups, amplifier polarity against board tree and snapshot, display timing against the OBS-003 registers and OBS-014 measurement, DT negative controls, host-built helpers, operator refusal/install/restore | PASS |
| Emulation | [system_guest.py](../tests/system_guest.py) `--profile L0-MEDIA` (QEMU virt with an ES1370 PCI sound card recorded to WAV): every L0-SYSTEM trial plus `oyster-media audio` with the real aplay/amixer and an analysis of the recording (tone durations at 440/660/330 Hz, level about -30 dBFS), LTris started through `oyster-padkeys` on the guest framebuffer and stopped, and `oyster-fbflip` refusing a single-buffered framebuffer | see CI `guest/result.json` |
| Physical | none | not tested |

The emulation exercises userspace, ALSA and SDL, not the ATM7039S I2S, DMA routing, PMIC, amplifier or display engine. The driver-specific checks (`pa-up`, `shutdown`) report N/A there.

## Reproduction

```sh
python linux/system/build_userspace.py --out build/userspace
python linux/system/media/build_media.py --userspace build/userspace --out build/system-media \
  --oracle research/adb/computational/gamepad-v1.json \
  --predictions research/adb/computational/evidence/tf1-datapath.json
ATM7039S_MEDIA_OUTPUT=build/system-media python -m unittest tests.test_media_profile
python linux/system/tests/system_guest.py --profile L0-MEDIA --zip build/system-media/ATM7039S-OPENOYSTER-MEDIA.zip \
  --oracle research/adb/computational/gamepad-v1.json \
  --kernel build/system-media/kernel-guest-system/arch/arm/boot/zImage --out build/system-media/guest
```

`approval-request-l0-media.json` is generated inactive. The physical session is in [the Part 3 guide](../../../baremetal/recovery/OPENOYSTER-PART3-PHYSICAL-TEST-GUIDE.md).
