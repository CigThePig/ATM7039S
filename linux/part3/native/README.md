# OpenOyster suite: native Linux drivers in one test UI

L0-BENCH answered OBS-012 with a purpose-built SD2 driver. This package moves the same questions onto the standard Linux drivers and gathers every check in one menu. One ZIP holds two opt-in profiles. Both use the physically tested L0 recovery stage, boot route, controller tree and Koriki selection rule. The [owner guide](../../../baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md) covers preparation, the boots and restoration.

| Profile | Kernel | Purpose |
| --- | --- | --- |
| **L0-NATIVE** | CPU0, plus upstream owl-s500 CMU (clock/reset), owl-dma and owl-mmc with the ATM7039S adaptations, i2c-owl, dmatest | Native TF1 reads through the MMC/block stack after SCR, DMA memcpy, clock tree and the PMIC identity |
| **L0-SMP** | The PR #15 four-core kernel and DT, without DMA, storage, I2C or CMU drivers | First secondary-CPU start, coherency, IPIs and local timers, isolated from new DMA |

L0-BENCH stays unchanged as the diagnostic fallback (`p3-bench-082c5828237d8`).

## Current package

`p3-suite-364251d70743d`, built at `5a22bd7fb1d1a2677c1f1f85a56f175a4f6c310b`. All eight boot files and every build identity from the CI artifact match a clean local build; only the toolchain path recorded in `profiles.json` differs. Both profiles use recovery stage `r3-96e78a2cbcf8a`, the one used physically for L0-BENCH. CI ran the generic guest trials and the [local guest record](../../../evidence/linux/part3-suite-guest.json) adds the Koriki-image positive control. Hardware results are pending. [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/48309740063/artifacts/16288732076) · [L0-NATIVE request](../../../baremetal/recovery/approval-request-l0-native.json) · [L0-SMP request](../../../baremetal/recovery/approval-request-l0-smp.json) · [Owner guide](../../../baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md)

## Test list

Each test prints `SUITE <id> <STATUS>` and its detail lines to the console and the RAM kernel log. A test whose device the running profile does not declare reports **N/A**. Automatic tests run in a child process with a deadline. A test that does not return disables the rest of its group (storage, DMA, I2C or SMP) for that boot, and the menu stays usable.

| Test | Profile | PASS means | Interface |
| --- | --- | --- | --- |
| Controller wiring | both | 22/22 pads seen pressed and released | evdev, bench page |
| Controller (Koriki rule) | both | 17/17 controls with `drop-A` or `drop-C` decided | evdev, bench page |
| Drivers bound | both | Every driver the tree declares is bound | sysfs |
| Clock tree | NATIVE | `dev_pll` and `dev_clk` 600 MHz, `i2c1_clk` 100 MHz, SD2 and DMAC clocks registered | debugfs `clk_summary` |
| DMA memcpy | NATIVE | 16 dmatest memcpy transfers (16 KiB) verified, 0 failures | dmatest |
| TF1 card after SCR | NATIVE | Card identified as SD (CID, CSD and SCR read) | sysfs, `mmc0/ios` |
| TF1 write protection | NATIVE | Disk reported read-only and `open(O_WRONLY)` refused; nothing is written either way | block device |
| TF1 LBA 4097, 4098 | NATIVE | Both sectors equal the Koriki image after SCR, the OBS-012 failure point | `O_DIRECT` reads |
| TF1 multiblock | NATIVE | The 1,048,064-byte loader window and 726,396-byte U-Boot image equal the catalogue | `O_DIRECT`, 64 KiB and 256 KiB requests |
| TF1 repeat reads | NATIVE | The loader window matches three times, at 4 KiB, 32 KiB and 256 KiB request sizes | `O_DIRECT` |
| I2C1 PMIC identity | NATIVE | One `I2C_RDWR` to 0x65 returns ATC2603C `CHIP_VER` (0xDC) in range | i2c-dev |
| CPUs online | SMP | `0-3` online | sysfs |
| Per-CPU execution | SMP | A pinned worker ran on each CPU | `sched_setaffinity`, `getcpu` |
| Cross-CPU coherency | SMP | 400,000 atomic adds and 16,000 ring handoffs with payload checks, no errors | shared memory |
| Local timers and IPIs | SMP | TWD ticks and rescheduling IPIs increase on all four CPUs | `/proc/interrupts` |
| Parallel computation | SMP | Four parallel 2 MiB SHA-256 streams equal the CPU0 results | shared memory |
| Kernel log errors | both | No error-level kernel message | `/dev/kmsg` |

The home menu has **Tests** (A runs or opens a test, X shows details), **Run all compatible tests**, **Repeat failed tests**, **Results**, **Export results** and **About this build**. Results and exports carry the profile and build identity.

## Native driver adaptations

[`0004-linux-atm7039s-owl-dma-mmc.patch`](0004-linux-atm7039s-owl-dma-mmc.patch) adds ATM7039S variants to the upstream drivers. The vendor S500 kernel (`owl_hdmac.c`, `gl520x_mmc.c`) and the Koriki runtime are the references.

- **owl-dma** (`actions,atm7039s-dma`). Descriptors set `DIS_TYPE1` as the vendor does without ACP. The channel `MODE` register takes the first descriptor's mode at start. Status is cleared by writing `0x7f`, which the vendor treats as write-1-to-clear. Alignment and secure errors are enabled and logged. Pause and resume are not registered, because channel offset `0x28` is `ACP_ATTR` on this chip, not pause.
- **owl-mmc** (`actions,atm7039s-mmc`). Data transfers enable the hardware data timeout (`0xE4000000` vendor mode). Data CRC and timeout status are checked after transfer end. Errors terminate DMA and run the vendor's controller reset. With `atm7039s,read-only`, the driver rejects every data write and the erase, write-protect, lock and program-CSD commands with `-EROFS` and reports the card read-only. High-speed and UHS capabilities are not added.
- The SCR, status and data blocks all use the dmaengine linked-list path that Koriki uses. L0-BENCH used the direct DMA mode, which returned corrupted sectors after SCR in OBS-012.

The [native tree](atm7039s-rg35xx-l0-native.dts) is the L0-BENCH tree without the bench node, plus the CMU (`0xb0160000`), DMA (`0xb0260000`, 12 channels, SPI 57–60), SD2 (`0xb0238000`, SPI 44, DRQ 4, 4-bit, at most 25 MHz, non-removable) and I2C1 (`0xb0174000`, SPI 26, 400 kHz). It has no I2C client node. The config ([`native.config`](native.config)) keeps the ATC260x MFD, regulators, power reset, pinctrl, PM domains and SMP off. Every filesystem is off, so no partition is ever mounted.

## Not in these profiles

| Area | State | Blocker |
| --- | --- | --- |
| TF2 (SD0) | Not enabled | Pins shared with the UART and card detect on a GPIO; needs a native pinctrl state that does not disturb the gamepad driver. |
| Pinctrl, GPIO, SIRQ | Gamepad keeps its input-only driver | Upstream `pinctrl-s500` claims the same GPIO block. A switch needs an equivalent gamepad tree first. |
| ATC2603C PMIC, regulators | Identity read only | The upstream MFD probe programs the interrupt block. Regulator control needs a reviewed constraint table. |
| Audio, display, backlight, USB | Not started | No upstream S500 drivers for I2S/codec, LCD/DE or USB PHY. Simplefb remains the display. |
| RTC, watchdog, thermal, ADC, PWM | Not started | No upstream S500 drivers. The ATC2603C RTC and ADC depend on the MFD. |
| CPU frequency, voltage | Off | Out of scope until performance work, per repository rules. |

## Verification (offline; nothing here is physical)

- **Build checks** ([`build_native.py`](build_native.py)). Required and forbidden options for each profile, linked symbols and match strings, the exact DT delta from L0-BENCH, the read-only MMC node, the initramfs and the composite layout.
- **Generic ARM guest** ([`tests/suite_guest.py`](tests/suite_guest.py)). QEMU runs the packaged init and controller tree on generic kernels built from the same patched sources. It drives the menu with synthetic pins: run all, repeat failed (only failed tests run again), export, details, a single rerun and an interactive page. Storage tests read a QEMU SD card through SDHCI and the same block stack. A synthetic card must fail the catalogue checks. With `--card`, the verified Koriki image head must pass every data check, and a copy with one changed byte in LBA 4098 must fail them as designed. QEMU cannot present a read-only SD card, so write protection must FAIL in the guest; the target driver's read-only path needs the handheld. Guest drives use `snapshot=on`. The SMP profile runs on four CPUs and on two as a negative control. The CMU, DMA, SD2 and I2C1 hardware does not exist in QEMU, so those tests report N/A there.
- **Operator CLI** (`tests/test_part3_operator.py`). Each suite profile requires its own inactive request and the exact ZIP.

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
```
