# OpenOyster native-driver suite

The [owner guide](../../../baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md) covers preparation, testing and restoration. The tested build and paired Windows tools are listed on [PR #15](https://github.com/CigThePig/ATM7039S/pull/15). [Physical results OBS-013–015](../../../baremetal/physical/2026-12-09-openoyster-suite/README.md) supersede the pending hardware status: native PASS; peripheral RTC FAIL, timing PARTIAL, manual scanout PASS; SMP secondary startup FAIL. Preserve the exact tested code and treat remaining issues as separate follow-up work. The three profiles use the L0 recovery route and the established Koriki controller rule.

| Profile | Hardware exercised | Isolation |
| --- | --- | --- |
| L0-NATIVE | Native CMU, DMA memcpy, TF1 data after SCR and the PMIC revision read | CPU0, read-only SD2 host, no filesystem, no PMIC MFD |
| L0-PERIPH | PWM0 backlight, SoC temperature, soft TWD timer, PMIC RTC/ADC, inherited DE/LCDC and an owner-operated colour-bar flip | CPU0, no MMC or block layer, audio/USB/SIRQ disabled |
| L0-SMP | Secondary CPU startup, affinity, atomic/ring coherency, local timers and IPIs | No native DMA, SD, I²C, CMU or peripheral test drivers |

## Review findings

- **DMA and TF1.** The vendor uses block events for cyclic transfers and reads channel IRQ status before acknowledging it. The native handler now treats alignment and secure-access faults as failures even with completion set. It remembers the failed cookie and residue, checks for hardware idle and suppresses further DMA if containment cannot be confirmed. MMC and dmatest retain mappings on an unconfirmed stop. The TF1 check reports card discovery/SCR, block write protection, single-sector signatures and multiblock/repeat data separately. Firmware has used the same SD2 buffer sizing; the linked-list/SCR comparison still needs the handheld. The direct [L0-BENCH candidate](../bench/README.md) remains available.
- **Test isolation.** MMC can issue read DMA during boot. The suite checks DMA containment before starting DMA, storage or audio workloads. A userspace deadline requests cancellation, suppresses dependent work and lets independent groups continue. A confirmed stop and a completed data mismatch have separate diagnostics. Results export to the console and RAM kernel log. Photograph results for this handheld run.
- **Audio and USB.** Their code is built for review, with both target DT nodes disabled. Upstream S500 already uses the 45.1584 and 49.152 MHz PLL table. PCM error/termination ownership, I²S mux/dividers, PMIC sequencing and speaker polarity still need work. USB aborts a failed power acknowledgement and checks reset errors, but DWC3 child creation does not establish when hardware reset occurred. PHY programming, reference voltage and reset order still need target evidence before enabling the node.
- **PMIC.** The parent reads the revision and creates only RTC and ADC children. SIRQ2, interrupt reset/mask/pad writes, charger, regulators, power-off and onkey are outside this profile. Each ADC channel is checked against its enable bit in the ATC2603C data sheet before reading a sample. RTC results require a stable, valid date and measurable progression.
- **Display.** Simplefb owns the inherited framebuffer. The display driver checks the layer geometry and commit mechanism before changing the scan-out address. It retains the colour-bar allocation and reports uncertainty if restoration cannot be confirmed. The display test measures frame timing in the selected test, not at probe.
- **SMP.** The target-specific mailbox and SPS/CMU sequence comes from the vendor and Koriki. An unacknowledged armed launch clears the mailbox and halts with ARM startup data held in place. An independent SMP boot protects the other experiments from a first-time startup failure.

## PR #16 part 2 corrections (offline only; no physical result yet)

- **SMP, OBS-015 (CPU0 only, no panic).** The 0002 launch refused a core when its mailbox slot was non-zero. The ATM7051 ROM writes its own WFE marker (0x2222) into the flag slot of each waiting core (Leopard `platsmp.c`), and the first refusal also cleared `smp_ready`, so CPUs 1-3 were never armed and no timeout or panic could follow: exactly OBS-015. [0003](../../patches/0003-atm7039s-smp-startup-report.patch) disarms the flag, writes and reads back the entry address and the 0x55aa flag, treats each core independently, and releases a domain that was already acknowledged but held in reset. Each core's stage (`mailbox`, `power`, `debug-reset`, `armed`, `entered`, `no-entry`), result and SPS/CORECTL/mailbox values are logged and readable at `/sys/kernel/atm7039s_smp/report`; the suite's CPUs test shows them. The 1 s entry timeout still halts with the report on screen. `verify_smp.py` runs the linked code against nine register scenarios, including the OBS-003 state with the ROM marker (the old code reproduces OBS-015 there: -16, -19, -19, nothing written).
- **TWD and watchdog windows (for any SMP + peripheral profile).** The soft watchdog maps 0xb0020600-0x63f but uses only 0x20-0x34; the per-CPU TWD clockevent uses 0x00-0x0c. The registers are disjoint, the DT windows overlap. Before one kernel has both, narrow the watchdog to `<0xb0020620 0x20>` with its offsets rebased; until then SMP and the watchdog stay in separate profiles.
- **RTC, OBS-014 ("no RTC device").** The kernel had the RTC class and driver but not `CONFIG_RTC_INTF_SYSFS`, so `/sys/class/rtc/rtc0` had no `name`, `date` or `since_epoch` (and the driver's `rtc_ctl` group was not added); the suite read `rtc0/name`. `periph.config` now enables it (L0-SYSTEM and L0-USB inherit it). The suite finds the PMIC RTC through its parent device instead of assuming rtc0, and separates "driver not bound", "bound but not registered" and "registered without class attributes". Still read-only: no set_time, alarm or oscillator write.
- **USB.** [0010](0010-linux-atm7039s-usb-phy-lifecycle.patch) makes the 0008 glue the core's generic USB2 PHY: the vendor analog and device-mode PHY settings are written after each DWC3 soft reset (core init, resume and, through `phy_calibrate()`, gadget connect), and removal or probe failure restores the PLL, LDO, bias and power domain. Used only by the separate [L0-USB](../../system/usb/README.md) profile; L0-PERIPH keeps 0008 with its node disabled.
- **Suite presentation.** BLOCKED is a new status for a test whose prerequisite is missing (the per-CPU tests with fewer than four CPUs online); it names the prerequisite and does not run. Details wrap at 75 columns and scroll with Up/Down. The suite draws its own title bar (the bench logo overlapped every title). Kernel log errors are listed first with time stamps. Results are also exported as JSON (`SUITE-JSON` console lines and `/run/oyster/suite.json`).

## PR #16 part 3 (offline only; no physical result yet)

- **Display timing, OBS-014 PARTIAL.** The hardware was right and the expectation wrong. OBS-003 shows `CMU_LCDCLK = 0x1103`: DEV_CLK (600 MHz) /7 /4 = 21.428571 MHz, so 706 x 502 clocks take 16,539 µs (measured 16,534/16,545). The tree claimed 20 MHz, which that divider cannot produce, giving the 17,720 µs expectation; its porches were also swapped. The shared PERIPH/SYSTEM/USB/MEDIA tree now has the measured mode, so the suite display test compares against 16,539 µs. Only the expectation changes; nothing reprograms the panel. [0012](0012-linux-atm7039s-display-flip.patch) reads the clock back from the CMU (`pixclk_hz`) and adds the double-buffered `/dev/fb1`, used by [L0-MEDIA](../../system/media/README.md).
- **Audio.** [0011](0011-linux-atm7039s-audio-playback.patch) completes playback on 0007: active-low speaker amplifier (vendor board tree, OBS-003 GPIO state) enabled only while streaming with the speaker switch on and no headphone, headphone detection on GPIOA28, transmitter start/stop in the DAI trigger, clocks changed only while stopped, stop and amplifier off on `hw_free`, removal and shutdown, state counters. Enabled only in L0-MEDIA; the L0-PERIPH node stays disabled.
- **TF2 and card writes (deferred).** TF2 is not enabled: at handoff its data pins are muxed to other functions (MFP_CTL2), the card-detect input is off and its supply is a PMIC switch, whose control is outside every profile. Writes stay refused by the host (`atm7039s,read-only`) and `BLKROSET`. A scratch-write experiment needs a host-level write window limited to an owner-created scratch partition on a spare card, a qualified SD write path (CMD24/25, busy, DMA to device) and separate owner acceptance; none of that is built.

## Offline verification

The suite job builds all three targets and checks kernel configs, device trees and memory layouts. It exercises the generic ARM menu and storage negative controls in QEMU, runs the linked SMP launch code with synthetic MMIO, checks DMA interrupt/stop logic with synthetic W1C registers and runs the peripheral kernel against QEMU watchdog and RAM-backed PWM and display registers. These models do not establish hardware timing, PMIC electrical behavior or successful handheld operation.

## Reproduction

```sh
python tools/linux_build.py fetch
python linux/part3/native/build_native.py --out build/native \
  --oracle research/adb/computational/gamepad-v1.json \
  --predictions research/adb/computational/evidence/tf1-datapath.json
python linux/part3/native/tests/suite_guest.py --zip build/native/ATM7039S-OPENOYSTER-SUITE.zip \
  --oracle research/adb/computational/gamepad-v1.json \
  --native-kernel build/native/kernel-guest-native/arch/arm/boot/zImage \
  --smp-kernel build/native/kernel-guest-smp/arch/arm/boot/zImage --out build/native/guest
python linux/part3/native/tests/periph_emulation.py --kernel build/native/kernel-periph \
  --linux-src build/native/linux-src --out build/native/periph-emulation
```
