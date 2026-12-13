# OpenOyster PR #17: corrective engineering after OBS-016–019

Offline work only. Nothing here is a physical result. The tested PR #16 binaries and their results (OBS-016 SYSTEM PASS, OBS-017 SMP PARTIAL with four cores, OBS-018 USB PASS, OBS-019 MEDIA FAIL at `R3: STARTING LINUX`) stay as recorded in the [physical record](../baremetal/physical/2026-12-12-openoyster/README.md). Every build in the PR #17 package is a new execution candidate with a new identity.

## Findings and changes

| Area | Finding | Change | Evidence class | Physical question |
| --- | --- | --- | --- | --- |
| **MEDIA boot (OBS-019)** | The 0012 page-flip framebuffer was linked and registered before simplefb and became fb0. fbcon takes over only fb0, and the flip driver refuses fbcon's open, so no console was bound. `register_framebuffer()` then returned that error after registration, and the driver freed a still-registered framebuffer, which the launcher opens as `/dev/fb0`. Memory layout (image ends below the stage area) and the audio probe (bounded waits) were checked and ruled out. | [0013](../linux/part3/native/0013-linux-atm7039s-display-console-order.patch): defer until the console framebuffer is bound, register after it, unregister before freeing on error. MEDIA built on L0-USB so the USB link can collect a failed boot. Details in the [MEDIA README](../linux/system/media/README.md). | Target-kernel emulation: the PR #16 kernel (rebuilt byte-identically) reproduces the defect, the corrected kernel passes. Generic ARM, not ATM7039S. | Kernel text and launcher appear on L0-MEDIA |
| Why PR #16 missed it | No check ran the target kernel's framebuffer probe order: the PERIPH emulation disables simplefb and has no flip driver, the generic guest uses another kernel and tree, `lifecycle.c` extracts functions. | CI runs [media_emulation.py](../linux/system/media/tests/media_emulation.py) on every MEDIA build (target zImage, console binding, text on the inherited framebuffer, fb error path). | CI | — |
| **SMP TWD clock (OBS-017)** | `smp_twd: clock not found -2`: the TWD node had no clock, so the driver calibrated against jiffies. Vendor clock tree plus OBS-003 registers give PERIPHCLK = COREPLL 600 MHz / (CMU_BUSCLK[22:20] + 1 = 8) = 75 MHz. The vendor kernel binds `smp_twd` to PERIPH_CLK. | Fixed 75 MHz clock on the TWD node of the SMP tree, with the derivation in the tree; build checks updated. | Source and register derivation | No clock error; *irqs* ticks in range at 75 MHz |
| **SMP timer/IPI test (OBS-017)** | The old test kept CPUs busy only for the short ring workload; NO_HZ idle CPUs then stop ticking, so a CPU could show no ticks (Run all PARTIAL, individual PASS). Its IPI check used cumulative counts with no stimulation. | `irqs` now pins a one-second busy worker on every CPU, checks each CPU's ticks against HZ measured from jiffies (which follow the clocksource, not the TWD), reports the kernel's local timer rate from `/proc/timer_list`, and counts rescheduling plus function-call IPIs during a pinned pipe ping-pong (200 rounds per CPU pair, ≥ 100 IPIs per CPU required). Parsers covered by `test_suite_diagnostics`. | Selftest and SMP guest in CI | *irqs* PASS in Run all |
| SMP mailbox ordering | The post-test PR #16 correction (flag cleared before power/reset release) is in this revision, so this package's SMP build includes it; it has not yet run on hardware. | No further change. | Code review | Four cores start |
| **GIC PPI14 (OBS-016/018)** | The private watchdog node declared PPI14 level-high. The Cortex-A9 fixes ID30 as rising-edge with read-only configuration bits, so `gic_configure_irq()`'s write did not stick and the GIC driver warned. The warning itself shows the bit reads back as edge. Unrelated to the TWD clock. | Watchdog interrupt is now edge-rising (`<1 14 0x101>`) in the shared PERIPH tree (SYSTEM/USB/MEDIA) and its emulation. | Source review | Warning gone in L0-SYSTEM |
| Results screen overlap (OBS-016) | The 8-pixel build label at y 64 overlapped the first row at y 70. | Label at y 60, with a compile-time check. | Build | Label clear of row 1 |
| RTC date (OBS-016/018) | The RTC reads and advances. 2022-01-21 is the calendar the PMIC RTC holds. The Linux driver is read-only by design (no `set_time`), so Linux never set it; the value was last set by other software or at the factory. | None. No write path added. The suite still reports the date, and treats dates before 2010 as unset (PARTIAL). | Code review | — |
| "Kernel memory protection not selected" | `STRICT_KERNEL_RWX` is off. On ARM it aligns text, rodata and data to 1 MiB sections, growing the decompressed image by up to about 3 MiB. The MEDIA image (about 5 MiB) would then approach the 0x800000 stage limit checked by `linux_memory_layout.py`. | Deferred deliberately: enabling it needs a memory-layout review and is not a functional need for the read-only development profiles. The warning is kept. | Source review | — |
| oyster-link snapshot | MEDIA diagnostics were missing from the snapshot. | Adds fb0/fb1 names, vtcon1 name and bind, display and audio `state`, `/proc/asound/cards`. They are optional: on profiles without these devices they show as absent, not as PARTIAL. | Unit tests | Snapshot PASS on L0-MEDIA |

## Review of the PR #16 Codex corrections

| Correction | Review |
| --- | --- |
| SMP mailbox disarm before release | Correct. The flag is cleared and read back before power/reset release and again before the address write; the flag is still set last. |
| Userspace integrity | Correct. Sizes and hashes are checked before the build, around the initramfs read and before packaging devfs. |
| Launcher input | Correct for the built-in gamepad: one event per read, releases before repeat, finite timeouts. A device that hangs up is closed, not reopened. If every input device disappeared the launcher would wait without input; not reachable with the built-in gamepad. No change. |
| Speaker semantics | Correct. Tone 1 plays with the logical speaker switch off, tone 2 with it on; only "heard only tone 2" is PASS. The automatic audio test keeps the speaker off. |
| USB progress | Correct; extended here for optional items. |
| Descendant cleanup | Correct. The subreaper kills and reaps adopted descendants for up to 5 s and otherwise holds a recovery screen instead of starting another workload. |
| Atomic suite JSON | Correct. Temporary file with `O_EXCL`, complete writes, `renameat`, previous document kept on failure. |

## Not changed

No SD writes, TF2, native power-off, GPU acceleration, RTC writes or hardening options. No kernel messages suppressed, no delays added, no pass criteria relaxed.
