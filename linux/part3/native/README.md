# OpenOyster suite: native Linux drivers in one test UI

L0-BENCH answered OBS-012 with a purpose-built SD2 driver. This package moves the same questions onto the standard Linux drivers and gathers every check in one menu. One ZIP holds three opt-in profiles. Both use the physically tested L0 recovery stage, boot route, controller tree and Koriki selection rule. The [owner guide](../../../baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md) covers preparation, the boots and restoration.

| Profile | Kernel | Purpose |
| --- | --- | --- |
| **L0-NATIVE** | CPU0, plus upstream owl-s500 CMU (clock/reset), owl-dma and owl-mmc with the ATM7039S adaptations, i2c-owl, dmatest | Native TF1 reads through the MMC/block stack after SCR, DMA memcpy, clock tree and the PMIC identity |
| **L0-PERIPH** | CPU0, the L0-NATIVE kernel without MMC or block layer, plus the forward-ported vendor PWM, temperature sensor and soft-mode TWD watchdog, upstream pwm-backlight, and the upstream ATC260x MFD on SIRQ2 with the forward-ported read-only RTC and auxiliary ADC, forward-ported I2S0 + ATC2603C playback, USB device mode (vendor DWC3 glue sequence, upstream DWC3 core, serial gadget), and the forward-ported display engine/LCDC driver, which adopts the bootloader mode | Backlight brightness through PWM0, SoC temperature, watchdog timing and a soft expiry that never resets, PMIC clock and voltages, DMA-paced playback and the speaker (owner answers), USB enumeration by a computer, the display mode and frame rate, and a scan-out flip to colour bars (owner answers). The card is not accessed. |
| **L0-SMP** | The PR #15 four-core kernel and DT, without DMA, storage, I2C or CMU drivers | First secondary-CPU start, coherency, IPIs and local timers, isolated from new DMA |

L0-BENCH stays unchanged as the diagnostic fallback (`p3-bench-082c5828237d8`).

## Current package

`p3-suite-364251d70743d`, built at `5a22bd7fb1d1a2677c1f1f85a56f175a4f6c310b`. All eight boot files and every build identity from the CI artifact match a clean local build; only the toolchain path recorded in `profiles.json` differs. Both profiles use recovery stage `r3-96e78a2cbcf8a`, the one used physically for L0-BENCH. CI ran the generic guest trials and the [local guest record](../../../evidence/linux/part3-suite-guest.json) adds the Koriki-image positive control. Hardware results are pending. [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/48309740063/artifacts/16288732076) · [L0-NATIVE request](../../../baremetal/recovery/approval-request-l0-native.json) · [L0-SMP request](../../../baremetal/recovery/approval-request-l0-smp.json) · [Owner guide](../../../baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md)

## Test list

Each test prints `SUITE <id> <STATUS>` and its detail lines to the console and the RAM kernel log. A test whose device the running profile does not declare reports **N/A**. Automatic tests run in a child process with a deadline. A test that does not return disables the rest of its group (storage, DMA, I2C, peripherals or SMP) for that boot, and the menu stays usable.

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
| Backlight via PWM0 | PERIPH | Brightness 100 then 1024 reach PWM0 at 20 kHz within 2 %; the original level is restored. The owner confirms the screen dims and brightens. | sysfs backlight, debugfs `pwm` |
| SoC temperature | PERIPH | Three conversions between 0 and 100 °C, within 5 °C of each other | hwmon `temp1_input` |
| PMIC real-time clock | PERIPH | The ATC2603C RTC reads a date after 2010 and advances 2–3 s in 2.2 s. A stopped or unset RTC is INCONCLUSIVE or PARTIAL. | sysfs `rtc0` |
| PMIC voltages (ADC) | PERIPH | BATV 3.0–4.4 V, SYSPWRV 3.0–5.6 V, SVCC 2.5–3.7 V, VBUSV and WALLV 0–5.6 V, die temperature −20 to 100 °C. `AUXADC_CTL0/1` are shown as found. | IIO |
| Watchdog (soft, no reset) | PERIPH | 2–3 s left one second after a 4 s start, and exactly one counted soft expiry after a missed ping | `/dev/watchdog0`, sysfs |
| Audio playback (I2S, DMA) | PERIPH | A 2 s tone at 48 kHz and a 1 s tone at 44.1 kHz (S32_LE stereo) finish within 15 % of their length, so DMA and the I2S clock run at the sample rate. The driver must report I2S0 pads and a completed PA power-up; otherwise PARTIAL. The speaker line is 1 while it plays. | ALSA PCM and control ioctls, sysfs `state` |
| USB device (to a computer) | PERIPH | The glue and DWC3 core bind and register a gadget controller with the serial gadget. With the USB port connected to a computer, the controller reaches `configured`: PASS, and a greeting line is written to `/dev/ttyGS0` (the computer shows a USB serial port). Not connected or not enumerated: PARTIAL with the controller state and the sensed VBUS, BVALID and ID bits. | sysfs `udc`, glue `state` |
| Display mode and frame rate | PERIPH | The LCDC size, porches, sync widths and inversion bits equal what the vendor driver writes for the board panel timing; the enabled DE layer scans the simple-framebuffer (address, 8-byte stride units, ARGB32, 640×480, no MMU); and eight frame commits give a period within 10 % of the panel timing (17.7 ms). A mismatch is PARTIAL; no frame commit is FAIL. | sysfs `state`, `measure` |
| Screen check (you answer) | PERIPH | Owner-operated: A points the layer at a driver-owned buffer of eight colour bars for 4 s; the kernel restores the menu by itself. UP (red, green, blue, white, cyan, magenta, yellow, black from the left): PASS; DOWN (bars, other colours or order): PARTIAL; RIGHT (no change): FAIL. | sysfs `flip`, owner |
| Speaker check (you answer) | PERIPH | Owner-operated: A plays a low tone with the speaker line at 0, X a high tone with it at 1. The answer (UP only low, DOWN only high, LEFT both, RIGHT neither) records which level turns the amplifier on. One tone heard: PASS; both: PARTIAL; neither: FAIL. | ALSA, owner |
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

## Forward-ported vendor drivers (L0-PERIPH)

These blocks have no upstream Linux driver. [`0005-linux-atm7039s-pwm-tsensor-twd.patch`](0005-linux-atm7039s-pwm-tsensor-twd.patch) rewrites the vendor S500 drivers against the Linux 6.12 driver model and keeps the vendor register sequences.

- **PWM** (`actions,atm7039s-pwm`, from `pwm-owl.c`). Atomic PWM API, four channels at `0xb01b0050`. `CTL[9:0]` holds counter − 1, `CTL[19:10]` comparator − 1 and bit 20 normal polarity. The source is losc below 512 Hz, otherwise hosc, with the vendor's prescale and counter. Channels are gated through the CMU `pwmN` clocks (`CMU_DEVCLKEN1` bits 23–26, divider and mux in `CMU_PWMxCLK`), which the upstream S500 CMU provides. A channel left running by the bootloader stays running. The vendor encoding cannot express 0 % duty, so an enabled 0 % request is written as the opposite polarity at 100 %, which holds the output inactive.
- **Backlight**. Upstream `pwm-backlight` on PWM0 with the board DT's values: 50,000 ns, 1024 steps, default 400. Pin muxing is inherited from the bootloader.
- **Temperature sensor** (`actions,atm7039s-tsensor`, from `owl_thermal.c`). hwmon only. It uses the vendor 11-bit sequence, takes five conversions, averages the middle three and applies the vendor formula. The ready poll is bounded to 10 ms. No thermal zone, trip point or cooling action is registered.
- **Watchdog** (`actions,atm7039s-twd-wdt`, from `owl_wdt.c`). The Cortex-A9 private watchdog in soft (timer) mode only. Watchdog (reset) mode is never set: an expiry is logged, counted in `soft_expiries` and stops the timer. The tick rate is read from `CMU_COREPLL` and `CMU_BUSCLK` and never changed. All register access runs on CPU0, because the block is banked per CPU. A watchdog found running at probe is left alone. The board DT names the timer block (`0xb0168000`) as the clock region, but the vendor driver reads `COREPLL` at offset 0, which is the CMU (`0xb0160000`). That node is disabled in the board DT, so the vendor driver never ran on this board.

[`0006-linux-atm7039s-atc2603c-rtc-adc.patch`](0006-linux-atm7039s-atc2603c-rtc-adc.patch) adds two cells to the upstream ATC260x MFD:

- **PMIC core**. The upstream `atc260x-i2c` MFD binds at I2C1 `0x65` with its interrupt on SIRQ2, level high, through the upstream `irq-owl-sirq`. Both match the board DT. Its probe writes three registers: the interrupt-block reset (`CMU_DEVRST` bit 2), `INTS_MSK = 0` and the EXTIRQ pad enable. The vendor core that Koriki runs at every boot makes the same three writes. The upstream regulator, power-off and onkey cells are created, but their drivers are off, so no regulator is touched and the POWER button behaves as before. The vendor SIRQ driver also configured a pad pull on the line; upstream does not.
- **RTC** (cell `atc2603c-rtc`, from `rtc-atc260x.c`). It uses the vendor layout and century rule and repeats each read until the seconds register is stable. It has no `set_time`, alarm or oscillator setup, so it never writes the PMIC. `rtc_ctl` shows `RTC_CTL`.
- **Auxiliary ADC** (cell `atc2603c-adc`, from `atc260x-auxadc.c`). IIO raw and processed values for BATV, VBUSV, SYSPWRV, WALLV, SVCC, IREF, BAKBATV and the die temperature, with the vendor conversions. The vendor enabled every channel by writing `AUXADC_CTL0`; this port never writes and reports both control registers as found. Current channels need the vendor's revision-dependent calibration and are left out.

The [peripheral tree](atm7039s-rg35xx-l0-periph.dts) is the native tree without the MMC node, plus these nodes, the SIRQ controller and the PMIC. [`periph.config`](periph.config) turns MMC, the block layer and the thermal framework off and keeps `WATCHDOG_NOWAYOUT` off.

### Audio (0007)

[`0007-linux-atm7039s-audio.patch`](0007-linux-atm7039s-audio.patch) ports the vendor ASoC drivers (`dai-owl.c`, `pcm-owl.c`, `link-owl.c`, `atc2603c-audio-codec.c`) as one platform driver, `actions,atm7039s-audio`. It has no upstream equivalent.

- **I2S0 and DMA**. CPU DAI at `0xb0100000` with the vendor `I2S_CTL`/`I2S_FIFOCTL` values. The generic dmaengine PCM uses owl-dma request 7 (the vendor `I2S_T`) in cyclic mode. Playback only: stereo, S32_LE, 44.1 and 48 kHz.
- **Clocks**. The upstream CMU's `i2stx`/`i2srx` clocks at 256 fs. **AUDIOPLL is set**, but only to the vendor's two values, 45,158,400 Hz and 49,152,000 Hz (one bit, `CMU_AUDIOPLL` bit 0). It is the only PLL rate these profiles set, and it is flagged for owner review in the session guide.
- **ATC2603C codec**. The vendor probe sequence for this board (`earphone_output_mode = 1`, non-direct drive), sent through the upstream MFD regmap: audio-block reset and SCLK enable (`CMU_DEVRST` bits 4 and 10), `PAD_EN |= 0x73`, `PMU_BDG_CTL` bit 6 set and bit 5 clear (the reference trim in bits 4:0 is never written), then the DAC/PA power-up with its CPU-fed anti-pop ramp. Each FIFO write waits at most 2 ms, so a stopped I2S clock ends the sequence instead of hanging the probe. Volume controls: DAC digital (`0..0xbe`) and PA (`0..63`). Microphone, ADC, earphone interrupt and ADC-key detection are not ported.
- **Pads and lines**. I2S0 is function 0 in `MFP_CTL0` bits 5:1; the driver reports that field and never changes it. The speaker amplifier enable is GPIO 40 (GPIOB8). The vendor codec and link drivers disagree on its polarity, so it is a raw control (`Speaker Enable Line`) that starts at the vendor link default (0); the speaker check asks the owner. GPIO 28 (earphone detect) is only read. The gamepad GPIO driver excludes bank B and owns the region, so the audio driver maps it without requesting it.

### USB device mode (0008)

[`0008-linux-atm7039s-usb-device.patch`](0008-linux-atm7039s-usb-device.patch) adds `dwc3-atm7039s`, a glue for the board's `actions,atm7059tc-usb` controller, which is a DesignWare USB3 DRD core. The upstream DWC3 core runs as its child in peripheral mode at high speed, with the built-in serial (ACM) gadget. The glue follows the vendor's ATM7059A path (`dwc3-actions.c`, the vendor `core.c` PHY code and `powergate-owl.c`):

- **Power**. The USB3 power domain (`SPS_PG_CTL` bit 10, acknowledged on bit 14 within 5 ms), with `RESET_USB3` held while it powers up. It is skipped if the domain is already on. Only this bit is touched; the generic `owl-sps` driver, which can switch unused domains off, stays out.
- **Clocks**. `CMU_USBPLL |= 0x7f`, the vendor's PLL and clock enables (the register has no rate field), then a USB3 reset pulse. **Flagged for owner review**, like AUDIOPLL.
- **PHY**. Bias enable, then the `USB3_P0_CTL` PHY LDO enable with the vendor reference select (3). **Flagged for owner review** as an internal PHY voltage setting. The vendor analog values are written before the core probes and again after its soft reset, then the vendor device-mode USB2 PHY settings for both ports (slew rate 2 from the board DT).
- **Not done**. VBUS/ID soft overrides (no vendor code sets them; the sensed bits are reported), host or OTG roles, and any ATC2603C charger or VBUS change.

### Display engine and LCD controller (0009)

[`0009-linux-atm7039s-display.patch`](0009-linux-atm7039s-display.patch) adds `atm7039s-display`, the register model of the vendor Owl DSS for the ATM7059A family (`de_atm7059.c`, `lcdchw.c`). The suite draws its menu through simplefb on the scan-out the bootloader set up, so the driver adopts that mode instead of tearing it down, as the vendor `lcdchw_check_boot_lcd0_inited()` path does. The vendor LCDC clock routine is empty too: the bootloader owns the display clock.

- **Checks**. The LCDC `SIZE`, `TIM0`–`TIM2` and enable bit against the values the vendor `lcdchw_display_init_lcdc()` writes for the board panel timing. The vendor maps `left_margin` to the front porch and `right_margin` to the back porch, and the DT `panel-timing` node follows that mapping. The DE output, path and enabled layer against the simple-framebuffer.
- **Frame timing**. The vendor commit bit (`PATH_CTL` FCR) is set with unchanged registers; the hardware clears it at the next frame. Eight commits give the frame period.
- **Flip**. sysfs `flip` takes 1–10000 ms: the layer address points at a driver-owned colour-bar buffer and a kernel work item restores the original address after that time, whatever user space does. Only the layer address and the commit bit are written.
- **Not done**. A cold mode set (display clock, LCD power GPIO 36, reset GPIO 35, pads) and a DRM/KMS driver. They need the display clock path, which the vendor leaves to the bootloader.

## Not in these profiles

| Area | State | Blocker |
| --- | --- | --- |
| TF2 (SD0) | Not enabled | Pins shared with the UART and card detect on a GPIO; needs a native pinctrl state that does not disturb the gamepad driver. |
| Pinctrl, GPIO, SIRQ | Gamepad keeps its input-only driver | Upstream `pinctrl-s500` claims the same GPIO block. A switch needs an equivalent gamepad tree first. |
| ATC2603C regulators, charger, onkey, power-off | Off (MFD core, RTC and ADC in L0-PERIPH) | Regulators need a reviewed table in which every rail is always-on with no voltage range, so Linux can never switch or retune one. The charger and power-off are outside the repository rules. |
| RTC writes, alarm; ADC channel enables, currents | Off | Setting the time, the alarm (which can power the board on), the vendor oscillator setup and the ADC enables are PMIC writes left for a later reviewed step. |
| Audio capture, earphone switching | Off | Microphone/ADC path, earphone interrupt and automatic speaker/earphone switching are not ported; the lines are reported. |
| USB host and OTG roles | Off | Host mode needs the OTG VBUS switches (GPIO 23 and 95) and PMIC VBUS control, which are outside these profiles. |
| Display cold start, DRM | Off | The 0009 driver adopts the bootloader mode. Setting the mode from cold needs the display clock path the vendor leaves to the bootloader; a DRM/KMS driver would build on the same register model. |
| CPU frequency, voltage | Off | Out of scope until performance work, per repository rules. |

## Verification (offline; nothing here is physical)

- **Build checks** ([`build_native.py`](build_native.py)). Required and forbidden options for each profile, linked symbols and match strings, the exact DT delta from L0-BENCH, the read-only MMC node, the initramfs and the composite layout.
- **Generic ARM guest** ([`tests/suite_guest.py`](tests/suite_guest.py)). QEMU runs the packaged init and controller tree on generic kernels built from the same patched sources. It drives the menu with synthetic pins: run all, repeat failed (only failed tests run again), export, details, a single rerun and an interactive page. Storage tests read a QEMU SD card through SDHCI and the same block stack. A synthetic card must fail the catalogue checks. With `--card`, the verified Koriki image head must pass every data check, and a copy with one changed byte in LBA 4098 must fail them as designed. QEMU cannot present a read-only SD card, so write protection must FAIL in the guest; the target driver's read-only path needs the handheld. Guest drives use `snapshot=on`. The SMP profile runs on four CPUs and on two as a negative control. The CMU, DMA, SD2 and I2C1 hardware does not exist in QEMU, so those tests report N/A there. The L0-PERIPH init runs in the guest too, where its new tests must report N/A.
- **Not emulated**: the PMIC, the I2S block and the USB controller. No QEMU model of them exists for this board. The MFD, RTC, ADC, audio and USB paths are checked by the build (config, linked symbols, DT resources) only. Their tests and the display test report N/A in the guest.
- **Peripheral emulation** ([`tests/periph_emulation.py`](tests/periph_emulation.py)). The packaged L0-PERIPH zImage boots on QEMU vexpress-a9. QEMU's Cortex-A9 private watchdog drives the forward-ported watchdog. The upstream CMU and the forward-ported PWM run on reserved RAM pages, with pwm-backlight on top. The host reads `CMU_PWM0CLK`, `CMU_DEVCLKEN1` and `PWM_CTL0` after each brightness step (boot 400, then 100, 1024, 0 and 400) and compares them with the vendor arithmetic, computed independently in the script. The watchdog must derive QEMU's 100 MHz from the simulated CMU page and stay alive while pinged. A missed ping must give exactly one soft expiry, 2 s after the last ping, with no reset or panic. This found and fixed the 0 % duty case. The temperature sensor is not emulated, because plain RAM cannot raise its ready bit. QEMU ignores watchdog reset mode, and the driver never sets it. The display driver runs on two RAM pages preloaded with the vendor LCDC values for the board panel and a 640×480 ARGB32 layer, both computed in the script. It must decode both blocks as matching and report the 17.7 ms panel period. Because RAM never clears the frame-commit bit, it must measure no period and refuse a flip, restoring the layer address. A comparison of both pages afterwards must show no write except that bit. The colour bars, the real frame timing and the scan-out need the handheld.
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
python linux/part3/native/tests/periph_emulation.py --kernel build/native/kernel-periph \
  --linux-src build/native/linux-src --out build/native/periph-emulation
```
