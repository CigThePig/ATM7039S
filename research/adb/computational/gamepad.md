# Original RG35XX controller mapping

The pinned Koriki v1.0 gamepad module contains 22 records, all active low. Seventeen are the primary layout. Five alternate GPIOs emit the same Start, Select, Menu and volume codes. The first OpenOyster trial recorded 12/17 working controls. The later L0-BENCH trial verified all 17 on the owner's original RG35XX using Koriki’s pad selection rule. [OBS-010](../../../baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-010-l0-gamepad-openoyster-17-primary-controls) · [OBS-012](../../../baremetal/physical/2026-12-07-linux-L0-bench/README.md) [D-pad physical result](https://github.com/CigThePig/ATM7039S/pull/12) · [Full machine-readable witness](gamepad-v1.json)

| Row | Conventional control | GPIO / bank offset | Koriki EV_KEY | Modern Linux event or alternate pad role |
| ---: | --- | --- | ---: | --- |
| 0 | Up | 86 / C22 | 544 | BTN_DPAD_UP |
| 1 | Down | 89 / C25 | 545 | BTN_DPAD_DOWN |
| 2 | Left | 88 / C24 | 546 | BTN_DPAD_LEFT |
| 3 | Right | 87 / C23 | 547 | BTN_DPAD_RIGHT |
| 4 | A, east | 91 / C27 | 304 | BTN_EAST (305) |
| 5 | B, south | 92 / C28 | 305 | BTN_SOUTH (304) |
| 6 | X, north | 90 / C26 | 307 | BTN_NORTH |
| 7 | Y, west | 93 / C29 | 308 | BTN_WEST |
| 8 | Start | 14 / A14 | 315 | BTN_START |
| 9 | Select | 15 / A15 | 314 | BTN_SELECT |
| 10 | L1 | 114 / D18 | 310 | BTN_TL |
| 11 | R1 | 116 / D20 | 311 | BTN_TR |
| 12 | L2 | 117 / D21 | 312 | BTN_TL2 |
| 13 | R2 | 115 / D19 | 313 | BTN_TR2 |
| 14 | Menu | 16 / A16 | 316 | BTN_MODE |
| 15 | Volume + | 20 / A20 | 317 | KEY_VOLUMEUP (115) |
| 16 | Volume − | 19 / A19 | 318 | KEY_VOLUMEDOWN (114) |
| 17 | Start alternate | 85 / C21 | 315 | SD1 clock pad |
| 18 | Select alternate | 84 / C20 | 314 | SD1 command pad |
| 19 | Menu alternate | 71 / C7 | 316 | DSI DN0 pad |
| 20 | Volume + alternate | 72 / C8 | 317 | DSI DP2 pad |
| 21 | Volume − alternate | 73 / C9 | 318 | DSI DN2 pad |

The released ARM module, SHA-256 `4427aa573dd5771f08f67fe39ab666c9ffc1c84b55e6767453acab3e68f90554`, copies 22 triples from `keypad_scancodes` at probe (`.text+0x48c..0x51c`). The poll builds a set from zero GPIO samples (`0x5c4..0x5e8`), emits changed EV_KEY values (`0x630..0x688`), and uses an initialization-time filter for one five-pin group (`0x68c..0x97c`). The filter looks up both five-pin groups by GPIO, compares their sampled masks, records a suppression mask, and emits release events for the five shared codes. Which group this handheld actually uses remains unmeasured. **December 6 update:** executing this routine shows that it suppresses the A group once A16, A20 and A19 all read asserted. Probe requests all 22 rows as inputs on every Koriki boot. The physical 12/17 result matches the alternate-wiring hypothesis, which this table supported before the trial. [Retrospective](retrospective.md) Reporting on 6.0C supports a board-variant interpretation. The alternate pad roles make enabling both layouts inappropriate for the first trial. The earlier Batocera module reproduces the first 17 pins in order with active-low flags and uses KEY_A, KEY_B, KEY_X and KEY_Y for the faces. Modern A/B use physical position codes. [Koriki release](https://github.com/rg35xx-cfw/Koriki/releases/tag/koriki_rg35xx_v1.0) · [Batocera comparator](https://github.com/rg35xx-cfw/batocera.linux/blob/961d8abcea18017e6c6275c914f81f3b3d72c760/board/batocera/actions/rg35xx/old_overlay/fsoverlay/userdata/system/modules/gpio_keys_polled.ko) · [6.0C report](https://4pda.to/forum/index.php?showtopic=1064339&st=2000)

For volume, the exact release's `S11joyaudio` loads joydev and runs `/usr/bin/joyaudio`. The binary reads `/dev/input/js0` and its press handler at `0x1057c..0x105c4` adds two for joystick button 11 and subtracts two for 12. Vendor joydev enumerates the advertised joystick keys in ascending code order. The released game's unique codes put 317 and 318 at indices 11 and 12 before the D-pad, so A20/C8 is the software volume-up mapping and A19/C9 the volume-down mapping. This establishes the released behavior independently of cap order on the owner's unit. [Vendor joydev enumeration](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/input/joydev.c#L808-L820) · [Extractor and bounded witness](extract_gamepad.py)

## Register and ownership review

| Bank | OUTEN / INEN / DAT | Supported mask | Observed OUTEN / INEN at OBS-003 |
| --- | --- | --- | --- |
| A | `0xb01b0000` / `0xb01b0004` / `0xb01b0008` | `0x0019c000` | `0x80e60000` / `0` |
| C | `0xb01b0018` / `0xb01b001c` / `0xb01b0020` | `0x3fc00000` | `0x8001c000` / `0x40` |
| D | `0xb01b0024` / `0xb01b0028` / `0xb01b002c` | `0x003c0000` | `0x03000000` / `0` |

Each bank starts at `0xb01b0000 + bank × 0x0c`. Accesses are 32-bit. OUTEN and INEN are ordinary direction bits. For a requested input, clear and verify OUTEN before setting and verifying INEN, preserving every other bit. DAT is read only. OBS-003 sampled all 17 selected OUTEN and INEN bits clear and GPIO clock bit 18 set at `0xb01600a0`. DAT with INEN clear gives no result about an attached button. [Vendor GPIO callbacks](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/arch/arm/mach-owl/gpio-owl.c#L32-L134) · [OBS-003 raw values](https://github.com/CigThePig/ATM7039S/blob/main/baremetal/physical/2026-12-01/diag2-register-values.txt)

Primary pads can alternatively serve Ethernet A14–A16/A19–A20, SPI0 C22–C25, I²C3 on C22/C25, UART0 C26/C27, I²C0 C28/C29, UART2 D18–D21, camera reset D18 and Wi-Fi wake D19. The L0 target has none of those controllers or GPIO consumers enabled. The related vendor pad table identifies pull-up fields for C22/C25 (PULLCTL2 bits 12/11), C26/C27 (PULLCTL1 bits 2/1) and C28/C29 (PULLCTL0 bits 8/9). All six were clear in the boot capture (`0x654`, `0x0203e001`, `0xe2`). Some pads are fixed-function or share mux groups, so pad names alone cannot determine electrical bias or the owner's cap wiring. The trial leaves inherited mux and bias unchanged. The gameplay path is direct GPIO. The release DT's ADC keypad and matrix are disabled, and the POWER PMIC input is independent. [Vendor pad data](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/arch/arm/mach-owl/pinctrl_data-atm7059.c)

TF1/SD2 selects the vendor NAND pad group via MFP3 bit 3, outside the requested GPIOs. Its PAD pull check, SD2 registers, GIC SPI 44 and DMA0/request 4 remain separate. The shared CMU word is read only by GPIO for bit 18, with no exclusive reservation of the shared clock-gate word. The gamepad uses polling and no GPIO IRQs or DMA. Future SD1, DSI, UART or Ethernet enablement must account for these pads. [TF1 research](../tf1-sd2-read-only.md) · [TF1 test implementation](https://github.com/CigThePig/ATM7039S/blob/2526bb3a1fd3fa85c85669c8ec7d037f7283a54b/linux/part3/tf1/tf1-test.c)

The pinned upstream Owl driver does handle the related bank registers, but its GPIO request sets OUTEN before the consumer can set input direction. Its S500 pinctrl consumes a full controller, clock and IRQ resources. Reuse Linux gpiolib and gpio-keys-polled above the existing allowlisted input-only provider. Test the independent table against the target DT and drive those exact GPIOs in generic ARM Linux with pixel and direction-register assertions. Deliberately swap shoulders, invert Menu polarity and request an excluded alternate to check test sensitivity. The target boot replay reaches Linux before GPIO probe. Neither ARM simulation establishes board wiring, idle bias or pad takeover on the actual unit. [Upstream Owl GPIO request](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/pinctrl/actions/pinctrl-owl.c#L534-L557) · [PR #12 verification and owner trial](https://github.com/CigThePig/ATM7039S/pull/12)
