# Power management, the long-press restart and the diag-2 termination mechanism (PR #11 part 2)

**Status: offline-validated implementation and one successful owner-operated physical shutdown.** See [physical closeout](../baremetal/physical/2026-12-01/diag2-results.md). The physical SYS_CTL2 value 0x2680 supports the enabled 8 s hardware reset explanation; watchdog control and reset status were zero at capture. The operator confirmed automatic power-off, remaining off and normal Koriki boot after restoration. The capture precedes shutdown; no rails were measured. The original design discussion below is retained as pre-test reasoning. Evidence classes follow [AGENTS.md](../AGENTS.md): *phys* (physical observation), *exec* (original firmware instructions under emulation), *static* (static firmware analysis), *vendor* (rg35xx-cfw vendor U-Boot/kernel source), *mainline* (upstream Linux source for the same PMIC), *derived* and *hyp* (hypothesis).

Sources (all pinned): vendor U-Boot `rg35xx-cfw/u-boot_s500@0a557e37`, vendor kernel `rg35xx-cfw/s500_kernel@81cc77b5`, Linux `v6.12` (`drivers/power/reset/atc260x-poweroff.c`, `drivers/input/misc/atc260x-onkey.c`, `include/linux/mfd/atc260x/atc2603c.h`, `Documentation/devicetree/bindings/mfd/actions,atc260x.yaml`), and the Koriki v1.0 U-Boot binary (payload SHA-256 `e0fdd70d…`).

## 1. Summary

| Question | Answer | Basis |
|---|---|---|
| How is the power button connected? | To the ATC2603C PMIC ON/OFF input; software sees it only through PMIC register `SYS_CTL2` (bit 15 = key down, 14/13 = short/long-press pending) | vendor (U-Boot `drivers/input/key_scan.c` reads `SYS_CTL2`; vendor `atc260x-onoff.c`), mainline onkey driver. Board schematic not available: *hyp* for the wiring itself |
| Who handles long presses? | The **PMIC hardware**: `SYS_CTL2` bit 9 `ONOFF_PRESS_RESET_EN` and bits 8:7 `ONOFF_RESET_TIME_SEL` (6/8/10/12 s) make it **reset** the system after the key is held. The binding gives the hardware default as **8 s** | mainline header + binding; vendor kernel never writes bits 9:7, it only services the "reset press pending" flag `SYS_CTL1` bit 10 |
| Why did a ≥10 s hold restart the device on 2026-12-01? | Most probably that PMIC long-press **reset**: it is a restart function, not a power-off. The payload was idle; nothing in it can reset or power off the device | *phys* (restart observed) + mainline/vendor (feature exists, default 8 s). **Measured on this unit:** SYS_CTL2=0x2680 (reset enabled, 8 s). The diag-2 payload reads `SYS_CTL2`, the `SYS_CTL1` wake/reset flags and the A9 watchdog to confirm or reject it |
| Is a watchdog involved? | No evidence for it. No firmware stage writes the watchdog block (`0xb0020600`, PR #10: 0 of 186 MMIO words); the A9 TWD watchdog is off unless written. A watchdog would restart without any key press | exec, a9-mpcore TRM. diag-2 reads `wdt.ctrl` and `wdt.rsr` (reset status) |
| What did removing the card do? | Not established. After the PMIC reset the Boot ROM finds no boot medium and (by the documented ROM behaviour) waits in ADFU/USB mode with a dark screen. A dark screen is **not** proof of power-off. The later "successful shutdown" may have been the ROM waiting state followed by another long press | *hyp*; the first test record does not distinguish them |
| How does the stock OS power off? | Linux `pm_power_off = owl_pm_halt()` → PMIC wake sources → `SYS_CTL3` EN_S2/EN_S3 → clear `SYS_CTL1.EN_S1` over I2C1 | vendor, mainline (§3) |
| Does a charger change shutdown? | Yes: with wall/USB power the PMIC cannot enter S4 ("deep power-down"); the vendor and mainline code then choose S3 instead | vendor `owl_pm_halt` ("if wall/usb is connect, cannot enter S4, only can enter S3"), mainline comment |
| Can a held key cause an immediate restart after power-down? | The long-press *wake* (`ONOFF_LONG_WK_EN`) powers the device on after a long press; holding the key through the power-down would therefore turn it on again. The operator does not touch the key during the diag-2 power-down | mainline/vendor field names; *derived* |
| Does the bootloader contribute? | The loader writes `SYS_CTL0 = (SYS_CTL0 & 0x1f) | 0xe0c0` (wake sources incl. `ONOFF_LONG`, `WALL`, `USB`, `RESET`, `HDSW`) and reads `SYS_CTL3`; nothing in the loader or U-Boot programs the long-press reset bits | exec (PMIC-002), vendor U-Boot `pmu.c` |

## 2. The power button and the restart

ATC2603C `SYS_CTL2` (`0x02`) per `atc2603c.h`: bit 15 ONOFF_PRESS (key state), 14 SHORT_PRESS pending, 13 LONG_PRESS pending, 12 ONOFF_INT_EN, 11:10 ONOFF_PRESS_TIME (short/long threshold), **9 ONOFF_PRESS_RESET_EN, 8:7 ONOFF_RESET_TIME_SEL**, 6 S2_TIMER_EN, 5:3 S2TIMER, 2 ONOFF_PRESS_PD, 1 ONOFF_PRESS_INT_EN, 0 PMU_A_EN.

* The mainline onkey driver programs bits 9:7 only when the device tree has `reset-time-sec` (0 disables, 6/8/10/12 select), and otherwise leaves the **hardware default (8 s)**.
* The vendor kernel's `_atc2603c_onoff_init` writes only bits 1, 2, 10–14 (key interrupt, 2 s short/long threshold); it registers an "onoff reset" interrupt on `SYS_CTL1` bit 10 (`ONOFF_PRESS_RESET_IRQ_PD`), i.e. the OS is merely *told* that the hardware reset is coming.
* Neither the loader trace nor vendor U-Boot writes `SYS_CTL2` bits 9:7.

Therefore, with no operating system, holding the key beyond the reset time makes the PMIC restart the system. On the bare-metal card that restart boots the diagnostic payload again, which matches the observation. diag-2 records `pmic.sys_ctl2` (bits 9:7 give the enable and the time on this unit) and `pmic.sys_ctl1` (bits 5–15: wake flags including `RESET_WK_FLAG` bit 6 and the reset-press pending bit 10), so the next physical capture tests this explanation directly. The test that would make the restart visible in the wake flags is a second boot after a long-press reset; that is a follow-up, not part of the default session.

## 3. The stock power-off path, end to end

1. User space → `kernel_power_off()` → `pm_power_off`, which the vendor platform sets to **`owl_pm_halt()`** (`arch/arm/mach-owl/pm-owl.c:1040`).
2. `owl_pm_halt()`: `shutdown_prepare()` (switch the PMIC driver to direct register access); wake sources = `RESET | ONOFF_LONG`, plus `WALL_IN | VBUS_IN` when a battery is present; `deep_pwrdn = 1` unless wall/USB power is present.
3. `set_wakeup_src(ALL, sources)` → for ATC2603C (`sc_atc2603c_pm_wakeup_src_desc`) a read-modify-write of `SYS_CTL0` bits 5..15 (IR 5, RESET 6, HDSW 7, ALARM 8, REMCON 9, RESTART 10, SGPIOIRQ 11, ONOFF_SHORT 12, ONOFF_LONG 13, WALL 14, VBUS 15) and of the WALL/VBUS-out bits in `SYS_CTL3`.
4. `_atc260x_pm_powerdown(deep_pwrdn)`: `SYS_CTL3` bits 15:14 (EN_S2, EN_S3) := `deep ? 00 : 01`; then `SYS_CTL1` bit 0 (EN_S1) := 0; then wait (the PMIC removes power).
5. Transport: `atc260x_reg_setbits` = 16-bit read-modify-write over I2C1 (`0xb0174000`), slave `0x65`, one index byte, two data bytes MSB first (vendor U-Boot `_atc2603c_reg_read/_write`, the same framing the loader uses: PMIC-002).

Mainline `atc2603c_do_poweroff()` performs the same three writes (wake sources `ONOFF_LONG | ONOFF_SHORT`; `SYS_CTL3` EN_S2/EN_S3; `SYS_CTL1.EN_S1 = 0`; 200 ms wait). Vendor U-Boot source has `atc260x_shutoff()` = EN_S2/EN_S3 clear + EN_S1 clear (no wake-source write). **Static check of the Koriki binary:** `atc260x_set_bits` is at `0x050008e0`; its only callers with `SYS_CTL3`/`SYS_CTL1` arguments are in `reset_cpu` (`0x05001e7c..0x05001eb0`: RTC alarm 3 s ahead, `SYS_CTL0` |= ALARM wake, `SYS_CTL3` = EN_S3, `SYS_CTL1.EN_S1` = 0). `atc260x_shutoff` is not linked. U-Boot therefore contains a *restart* routine but no reachable power-off routine, and calling into U-Boot after `bootm` is not safe in any case (its relocated image, stack and I2C state belong to a finished program).

## 4. Termination options

| Option | Verdict | Reason |
|---|---|---|
| Direct PMIC power-down from the payload (vendor/mainline sequence) | **Selected** for profile `full` | Three documented register fields, the exact sequence the stock OS uses at every power-off; no voltage, charger or regulator register is written; the PMIC state afterwards equals a normal stock power-off |
| Call U-Boot `reset_cpu`/`atc260x_shutoff` | Rejected | Not a power-off (alarm restart) / not linked; U-Boot runtime invalid after the handoff |
| Controlled restart into stock Linux | Rejected as default | The test card boots the payload again; restoring the card requires the device to be off first |
| Halt (WFI) + long press | Fallback only | §2: the long press is a PMIC *reset*, so it restarts the payload instead of switching off |
| Halt + powered card removal | Last-resort fallback | Worked once; electrical safety not qualified. diag-2 shows on screen whether SD2 and DMA were idle (`sd2.*`, `dma.ch*_start`) before anyone pulls the card |
| Battery drain | Last resort | Slow; leaves the battery deeply discharged |

## 5. The diag-2 power-down (profile `full`)

Implemented in `baremetal/diag/pmic.c` + `main.c: terminate()`; rows `term.*` of [measurements.json](../baremetal/diag/measurements.json). It runs once, only after the final export cycles have been shown.

**Gates (all must hold, otherwise *no* PMIC write is made):** I2C1 clock gate on (`CMU_DEVCLKEN1` bit 15), I2C1 `CTL.EN` set and `CLKDIV` non-zero (left by U-Boot; the payload never configures the bus); `SADDR` (`0xff`) reads `0x00ca` (the loader's own identity check); `SYS_CTL1.EN_S1` reads 1; `SYS_CTL0.ONOFF_LONG_WK_EN` (bit 13) already set (so a long press can switch the device on again — the payload never *enables* a wake source it found disabled).

| Order | Register | Mask | Value | Meaning | Verification |
|---|---|---|---|---|---|
| 1 | `SYS_CTL0` (0x00) | `0xffe0` | `0xe040` | wake = RESET, ONOFF_LONG, WALL, VBUS (vendor `owl_pm_halt` with battery); clears HDSW, ALARM, REMCON, RESTART_EN, SGPIOIRQ, ONOFF_SHORT; bits 4:0 kept | read back must equal |
| 2 | `SYS_CTL3` (0x03) | `0xc000` | `0x0000` | EN_S2 = EN_S3 = 0 → S4 (deep power-down, battery) | read back must equal |
| 3 | `SYS_CTL1` (0x01) | `0x0001` | `0x0000` | leave S1: the PMIC removes power | none (power is gone) |

Each step is a read-modify-write of only the masked bits; a register already holding the target value is not written. A NACK, timeout, abort or read-back mismatch stops the sequence **before** step 3 and shows `SHUTDOWN FAILED - NOT RETRIED` with the before/after values. If the CPU still runs 3 s after step 3 (expected when a charger is connected, because S4 is unavailable), the same failure screen is shown. There is no retry loop: each boot attempts the sequence at most once.

I2C transport: the exact stock U-Boot `i2c_transfer()` register sequence (CTL=0x80, DATCNT=2, TXDAT bytes, CMD `0x8f35` read / `0x8d05` write, poll `FIFOSTAT` for RNB/CECB) with every wait bounded (500 ms by the T0 time base, plus an iteration cap), and the stock error path (clear RNB, reset FIFOs, bounded wait). No clock, pin-mux, pull-up or divider register is written.

**Why these writes are acceptable** (allowlist review): they are the same three fields every stock power-off writes; no regulator, voltage, charger, battery-protection, thermal or OTP field is touched; the loader rewrites `SYS_CTL0` bits 5..15 at the next cold boot (`(old & 0x1f) | 0xe0c0`), so the wake-source change does not persist into normal use; the `SYS_CTL3` value is what any stock S4 power-off leaves.

**Offline validation** (`tests/test_baremetal_diag.py`, emulated PMIC; not physical): exact three writes in order and within masks; SADDR read first; no write with a wrong identity, with `ONOFF_LONG_WK_EN` clear, or after a NACK on step 2; one attempt only when the PMIC ignores the power-down; the readonly profile contains no call to the I2C write routine at all (static check) and makes no I2C access (emulated).

**Firmware-model note:** in the PR #10 PMIC model `SYS_CTL1` is a declared hypothesis with value 0 (the loader only prints it). Under that model diag-2 therefore *refuses* the power-down (EN_S1 not read as 1) — see [expected-capture.json](../baremetal/diag/expected-capture.json). That is a model limitation, not a prediction of the physical behaviour.

## 6. Observable criteria for the physical test

* **True power-off:** after the magenta `SHUTDOWN INITIATED` screen, the whole screen (backlight included) goes dark within about 1 s and stays dark; no boot logo appears for 30 s. The payload never switches the backlight or display off, so a dark screen after that screen means the rails were removed.
* **Confirmation:** after restoring the card, a normal power-on (hold ~3 s) boots Koriki. This exercises the `ONOFF_LONG` wake from S4.
* **Halted, not off:** a lit screen with `SHUTDOWN FAILED` or any diag-2 text.
* **Restart loop:** the Koriki backdrop or the diag-2 start screen reappears.

## 7. Recovery when the power-down fails

1. The screen shows `SHUTDOWN FAILED` and the CPU is halted with no storage or bus activity (diag-2 has finished every access). Photograph the screen.
2. If a USB cable is connected, unplug it and wait 30 s (nothing will happen: the payload does not retry).
3. Remove the card **while the failure screen is shown** (the payload is halted; SD2/DMA state is on page 3 of the summary).
4. Hold the power key ~12 s: the PMIC long-press reset restarts the device without a card (dark screen, ROM waiting). Hold again ~12 s if anything is shown. A dark screen here is *not* proof of power-off; leave the device on a non-flammable surface and check it is cool.
5. Restore the card on the PC (option 2) before any other use.

Remaining uncertainties after the first successful run: whether the board ties ON/OFF or HDSW in a way that changes wake behaviour; whether S4 is reachable on battery with this board's power path; the power LED behaviour (if any) in S4.
