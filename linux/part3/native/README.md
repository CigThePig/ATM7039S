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
