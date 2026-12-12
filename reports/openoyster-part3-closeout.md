# OpenOyster PR #16 Part 3: multimedia, storage review and final integration

This report describes historical offline development. Subsequent [OBS-016–019](../baremetal/physical/2026-12-12-openoyster/README.md) physically validated SYSTEM/USB, partially validated SMP, and recorded the MEDIA boot failure. MEDIA is excluded from new consolidated operator packages pending corrective work. The owner session is in [the Part 3 guide](../baremetal/recovery/OPENOYSTER-PART3-PHYSICAL-TEST-GUIDE.md).

## Profiles

| Profile | Content | Status |
| --- | --- | --- |
| L0-NATIVE, L0-PERIPH, L0-SMP | Suite package. PERIPH and every profile sharing its tree now expect the OBS-003 display mode | rebuilt, emulation PASS |
| L0-SYSTEM | Integrated CPU0 default: read-only storage, launcher, suite, display. No SMP, USB, audio or writes | rebuilt (time32 fix), guest PASS |
| L0-USB | L0-SYSTEM + USB device mode + `oyster-link` | rebuilt, guest PASS |
| L0-MEDIA | L0-SYSTEM + I2S0/ATC2603C playback, `/dev/fb1` page flipping, uinput, ALSA tools, SDL 1.2 games | new, guest PASS |

Experimental features stay in separate profiles: nothing unverified (SMP, USB, audio, storage writes) is in L0-SYSTEM.

## Findings and changes

| Area | Finding | Change | Physical question |
| --- | --- | --- | --- |
| Display timing (OBS-014 PARTIAL) | The DT claimed 20 MHz, which CMU_LCDCLK cannot produce. The handheld runs DEV_CLK 600 MHz /7 /4 = 21.428571 MHz (OBS-003), giving 16,539 µs, which matches the 16,534/16,545 µs measured. The porches were swapped. | Shared tree corrected (expectation only, no reprogramming). 0012 reads `pixclk_hz` back. The PERIPH emulation now seeds the handheld's TIM1/TIM2 values. | Suite display PASS, `pixclk_hz 21428571` |
| Presentation | No driver-owned buffers before Part 3 | 0012 `/dev/fb1`: two pages, pan + vsync wait on the frame-start latch, takeover on open and restore on close, stuck-restore protection | Flip test, launcher restored, alpha behaviour |
| Audio | Amplifier polarity, headphone detection, stop/teardown ownership were open | 0011: active-low amplifier only while streaming, jack polling, trigger-owned TX, `hw_free`/remove/shutdown quiesce, state counters | Tones audible at low volume, correct output, no noise after stop |
| musl and time32 | `CONFIG_COMPAT_32BIT_TIME` off: musl's short `nanosleep`/`pselect6`/`ppoll`/futex waits returned ENOSYS. BusyBox `sleep 2` took 40 ms, the launcher's SIGTERM→SIGKILL grace was 0, and `oyster-link`'s retry delay spun. | Enabled in `system.config` and required by the build; guest trial measures a shell sleep | none (applies to every system profile) |
| Launcher | A graphical child's helpers survived L1+R1 | Children run in their own session (setsid); stop signals go to the whole group | L1+R1 leaves a game |
| TF2 | At handoff the SD0 data pins are muxed to other functions (MFP_CTL2), card detect is off and the card supply is a PMIC switch outside every profile | Deferred; no node | — |
| Card writes | Native SD write path never exercised | Still refused (`atm7039s,read-only`, `BLKROSET`). A scratch experiment needs a host write window limited to an owner-made scratch partition, qualified CMD24/25 and busy handling, and separate owner acceptance | — |
| Power-off | Unchanged | Linux power-off stays absent; POWER-to-recovery remains the procedure | — |
| SMP + watchdog | Unchanged | No profile combines them; narrow the watchdog window first | — |

## Not done

- DRM/KMS: not needed for SDL 1.2 or the fbdev tools. SDL 2's KMS backend needs GBM/EGL and so the PowerVR stack, which is out of scope.
- Emulator workload: the candidates need SDL 2 or C++ toolchains that the pinned userspace does not have.
- Capture, microphone, PMIC audio IRQ, jack interrupts, rates other than 44.1/48 kHz.
- Automatic copy of the card tree (`devfs.squashfs`) by `card.py`. Games need a manual copy; the guide covers it.
- Structured export in L0-MEDIA: the card is read-only and USB is not in that profile. Results are photographed; L0-USB's snapshot gives files.

## Verification

See the PR description for run numbers. Every class below is offline:

- Build checks for every profile: kernel config, symbols and strings, DT diff from the parent profile, resource review, initramfs budget, ABI of each ELF.
- `tests.test_media_profile`: policy, tone clamp, process groups, amplifier polarity against board tree and snapshot, display timing against OBS-003/OBS-014 with the old 20 MHz value as a negative control, DT negative controls, helpers, operator refusal/install/restore.
- `periph_emulation.py`: the handheld TIM1/TIM2 decode as the corrected mode, expected period 16,539 µs.
- `system_guest.py --profile L0-MEDIA`: `oyster-media audio` with real aplay/amixer on an emulated ES1370. QEMU's WAV recording is analysed: 440 Hz for 9.65 s, 660 Hz for 1.95 s, the interrupted 330 Hz tone for 1.05 s, peak level −30.0 dBFS. LTris runs through `oyster-padkeys` and uinput; the helper exits with the game and removes its keyboard. The page-flip test refuses a single-buffered framebuffer (negative control). A shell `sleep 2` takes about 2 s.
