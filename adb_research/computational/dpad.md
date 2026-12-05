# D-pad verification demonstration

The original callback and parser fixtures passed and the Koriki replay reached early Linux. The first real ARM evdev wait still failed. The corrected guest completed its 60-second window with all four directions observed. This was one ordered, unblinded comparison, with zero owner boots avoided and no new physical observations.

## Independent expectation

The shipped [Koriki RG35XX v1.0](https://github.com/rg35xx-cfw/Koriki/releases/tag/koriki_rg35xx_v1.0) Linux 3.10.37 #75 module at `/BOOT/BATOCERA:/lib/modules/3.10.37/kernel/drivers/input/keyboard/gpio_keys_polled.ko` has SHA-256 `4427aa573dd5771f08f67fe39ab666c9ffc1c84b55e6767453acab3e68f90554`. The expanded disk hash is `d5bd300740884d80faee2fd3ae70d91f86e6a316610c56efc0e1f7545539d6ae`. The ARM module's `keypad_scancodes` rows contain three little-endian words each. The probe and polling disassembly show how the flag is copied and applied to the raw GPIO sample. [Table and instructions](evidence/legacy-witness.txt) · [Machine-readable projection](dpad-v1.json)

| Direction | Koriki row | GPIO | EV_KEY | Press level |
| --- | ---: | --- | ---: | --- |
| Up | 0 | 86 / C22 | 544 | Low |
| Down | 1 | 89 / C25 | 545 | Low |
| Left | 2 | 88 / C24 | 546 | Low |
| Right | 3 | 87 / C23 | 547 | Low |

The rows establish the software mapping and polarity. Direction labels follow the standard key codes. The owner has yet to confirm each physical key on this unit. In OBS-003 the GPIO gate was on and C22–C25 input enables were clear before Linux. The DAT sample in that condition leaves idle and pressed levels open. Related vendor tables identify alternate SPI0 ownership and I²C3 sharing on C22/C25. Both legacy controllers are disabled in the reference tree. The legacy DT's matrix node alone does not identify the shipped D-pad provider. [OBS-003](https://github.com/CigThePig/ATM7039S/blob/671e183d02c2d8c919a423b5029155b4692fc99d/baremetal/physical/2026-12-01/README.md) · [Vendor pad table](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/arch/arm/mach-owl/pinctrl_data-atm7059.c#L2879-L2890)

## The first difference

| Check | Observation and coverage |
| --- | --- |
| Original fixtures | The GPIO fixture executes linked ARM callbacks against a register proxy. The parser fixture replaces `poll`. Running /init without a device bypasses its wait. Koriki SD2 replay stops at `init_IRQ`, before GPIO probe or /init. |
| Original ARM /init in Linux | The input device registered. Its first wait returned an I/O failure about 4 ms after registration. [Serial log](evidence/guest-production-before-serial.log) |
| Linked syscall check | ARM nolibc called syscall 336, `ppoll_time32`. Both resolved configs disabled `CONFIG_COMPAT_32BIT_TIME`, and in both linked kernels the symbol aliased `sys_ni_syscall`. Syscall 168, millisecond `poll`, remained linked. [Disassembly and symbol evidence](evidence/arm-syscall-linkage.txt) |
| Corrected ARM /init in Linux | The same input mapping and driver fed real evdev. With syscall 168, the run recorded one press and release for each direction, all keys up at the end, zero repeats and zero loss. [Serial log](evidence/guest-production-final-serial.log) |
| Swapped mapping | C22 first expected Up `EV_KEY(544,1)`, but the mutated DT produced Right `EV_KEY(547,1)`. Final state for the plateau also differed. A DT-only checker catches the swap when its expectation stays pinned. The independently sourced expectation also catches it if the candidate’s own expected table is swapped with the DT. [Differential result](evidence/swapped-mapping.json) |

The guest uses QEMU virt and ordinary RAM to stand in for the gate and GPIO registers. Platform binding, polled keys, input core, evdev and the ARM syscall ran in Linux. A late invalid child also showed that probe failure can leave direction changes from earlier valid children. The early firmware replay separately verified the original Koriki SD2 acceptance and Linux prefix. [Firmware replay](evidence/firmware-final.json) · [Pilot package comparison](evidence/artifact-comparison.json)

## What the proof checked

The optional Lean example proves that OR enables the selected bits, AND with the inverted mask clears the selected bits, and both preserve every unselected bit of every 32-bit word. The no-op witness shows why preservation alone is insufficient. This is a proof of bit-mask properties. The actual defect surfaced when the program exercised real evdev and the real syscall ABI. [Lean source](Dpad.lean) · [Proof log](evidence/lean.log)

## Decision

Carry the corrected wait into the opt-in input profile and keep the real ARM evdev check. Preserve the focused linked GPIO, DT and Kconfig checks. Inherited mux and bias, physical DAT behavior, the visible handheld display, and recovery from the actual input completion screen remain open. One owner trial can observe directions, hold, diagonal, completion, recovery and restoration. These findings add no ADB measurements. [Current implementation and trial](https://github.com/CigThePig/ATM7039S/blob/modern-linux-bringup/linux/part3/input/README.md) · [PR #12](https://github.com/CigThePig/ATM7039S/pull/12)

The pilot used project revision `9fb9120a49ef49ae66b31bec92679764e8c99cf6` and Linux v6.12 `adc218676eef25575469234709c2d87185ca223a`. The original and corrected pilot packages were offline only. [Selected evidence checksums](evidence/SHA256SUMS) · [Source handoff checksums](evidence/handoff-archives.sha256)

[Graphical follow-on](dpad-graphical.md) applies the same independent mapping to live tiles and edge counts in the packaged ARM tester.
