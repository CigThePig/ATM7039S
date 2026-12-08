# Modern Linux implementation foundation

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

**Status at the time of this report: complete offline work for Part 1. No physical experiment was run or authorized. No Linux kernel has been built (Part 2) or booted (Part 4).** *Part 2 update: the kernel is built ([report](linux-kernel-construction.md)); one Part 1 omission was corrected there (`CONFIG_FB_DEVICE`, without which `/dev/fb0` does not exist).* Evidence classes follow [AGENTS.md](../AGENTS.md): *phys* (OBS-003 capture), *exec* (original firmware instructions under the PR #10 models), *static* (disassembly), *vendor* (pinned `rg35xx-cfw/s500_kernel`), *upstream* (Linux v6.12 `adc21867`), *derived*, *hyp*.

| Part | Scope | State |
|---|---|---|
| 1 | Physical evidence reconciliation and Linux implementation preparation | this report |
| 2 | Reproducible kernel, initramfs and uImage construction | complete: [linux-kernel-construction.md](linux-kernel-construction.md) |
| 3 | Instrumented boot diagnostics (markers, userspace diagnostic, export, power-down) | not started |
| 4 | Separately approved physical modern Linux boot and reconciliation | not started |

## A. Executive summary

The PR #11 physical record is internally consistent and independently reproducible: an independent parser verifies the capture, all five memory regions, the published register text, the optical decode report and the 21 card checks (46/46 checks), and an independent implementation of the comparison rules reproduces both the historical (196/55/385/26) and the corrected (179/55/402/26) counts row for row. Rebuilding the tested revision `dd14f99` with clang 18.1.3 reproduces image SHA-256 `6c0ffd94…` and build `d2-7433e5718b802`.

None of the 26 unexpected differences affects the first Linux boot. Thirteen are reset-value or Boot-ROM state that the model does not have, four are hardware self-clearing bits, four are confirmed model defects, and five remain unresolved. The final DTB and boot-code regions differ from the emulation **only** by the board-strap token and never-written storage, shown byte-exactly offline.

**The project can begin building a modern Linux kernel.** Part 1 fixes the source revision, a Kconfig fragment resolved against the real v6.12 Kconfig, a minimal DTS that the emulated original U-Boot accepts, the command line, the memory rules with a validator, the hardware-access policy and the checkpoint design. One issue blocks *physical* execution, not development: there is no established way to recover from an early kernel hang without removing the card while powered (PB-1).

## B. Most important discoveries

1. **The strap explains three differences.** U-Boot's board-variant probe (`0x5025e5c`) reads GPIOC6. When the strap is low, it prints `-----a7039` and drives C6 as an output. When high, it sets GD flag `0x100000` and later appends `allenS500=1`. The PR #10 runtime models the strap low; this unit reads it high. That accounts for `gpio.c_outen`, `gpio.c_inen` and the DTB token. *static + exec + phys.*
2. **The DTB differs only by that token and padding.** Remove ` allenS500=1` from the physical blob, fix three length fields and zero the 485 never-written padding bytes, and the result hashes to the emulated `978a127d…` exactly. *phys + derived.*
3. **Boot-code word = 2 physically.** This is the first physical corroboration of the reconstructed SD2 boot-code-2 path (PR #9). The 28 written bytes of the region (that word plus the `publish_globals` pointer table) are identical to the emulation; the other 100 bytes are never-written SRAM. *phys.*
4. **The I2C1 expectation was a harness defect.** The I2C device model ends checkpoint I with a 2-byte register read (`0x8f35`, DATCNT 2), as the hardware does. The diag-2 expectation took a stale word (`0x8c03`/0, from the early PMU probe) from the runtime's generic register file. *exec.*
5. **Boot-ROM state is visible at handoff.** NOR, NAND, shared-SRAM and SPI0 clocks are on; NAND DQS pulls and the CLKO_25M pad are configured; keypad pins are muxed to JTAG/UART5; almost every module is out of reset (only the GPU and Ethernet are held). No executed loader or U-Boot instruction does any of this, so it comes from reset values or the Boot ROM. A future clock/reset driver must not assume the modelled picture. *phys + static.*
6. **Linux entry conditions.** The SCU and PL310 are disabled, no CPU is in SMP mode, CPUs 2/3 are powered down, and the global and private timers are stopped. The CPU is in Secure SVC with SCR=0 and CPACR=0, and SCTLR.A=1, which the decompressor clears before any C code runs. The entry needs no shim. *phys + upstream.*
7. **The vendor kernel used upstream's timer scheme.** It used exactly what upstream `timer-owl` does: T0 free-running clocksource at a hardcoded 24 MHz, T1 clock event on SPI 11. It also enabled the PL310 with the same latencies as upstream S500. *vendor.*
8. **The original U-Boot accepts the candidate DTB.** In emulation, with the proposed `uEnv.txt`, it reaches the kernel entry with R2 = DTB, `/memory` correct, `console=tty0` last on the command line, initrd bounds published, and the framebuffer and reservation nodes preserved byte for byte. It changes only declared properties. Its `/memreserve/` again covers only the whole pages of the DTB (0x1000 of 0x1080), which is harmless because Linux reserves the blob itself. *exec.*

## C. The 26 unexpected differences

Full analysis (masks, writers, fields, sample stage, corrections): [physical-discrepancy-analysis.json](../evidence/hardware/physical-discrepancy-analysis.json). Firmware-backed attribution: [firmware-attribution.json](../evidence/hardware/firmware-attribution.json).

| Register | Phys → model | Classification | Linux priority | Basis |
|---|---|---|---|---|
| cmu.sd2clk | 0x0b / 0x05 | unresolved | nonessential | U-Boot set-clock `0x5024e40`; divider 12 vs 6, same parent; card-dependent request most likely |
| cmu.devclken0 | +bits 2, 4, 28 | reset/ROM state | later drivers | NOR, NANDC, SHARESRAM gates; no executed writer |
| cmu.devclken1 | +bit 10 | reset/ROM state | nonessential | SPI0 gate |
| cmu.devrst0 | 0xffbfffff / 0x795 | reset/ROM state | later drivers | everything released except GPU3D; model seeds unwritten bits 0 |
| cmu.devrst1 | 0xffefffff / 0x8006 | reset/ROM state | nonessential | everything released except Ethernet |
| gpio.c_outen, c_inen | C6 input / output | **model defect** | later drivers | strap modelled low (B1) |
| gpio.mfp_ctl1 | 28:26 → 1, 25:23 → 4 | reset/ROM state | later drivers | KS pins → JTAG/UART5 (vendor mux tables) |
| gpio.mfp_ctl3, pad_pullctl1 | CLKO_25M mux + pull | reset/ROM state | nonessential | RMWs preserve these bits |
| gpio.pad_pullctl2 | DNAND_DQS/DQSN pulls | reset/ROM state | nonessential | consistent with a ROM NAND probe |
| gpio.debug_oen0 | 0 / 0x20000000 | unresolved | nonessential | stored and read back at `0x50008c4/8`; physical 0 |
| ddr.upctl_040 | MCMD bit 31 clear | hardware self-clear | nonessential | the loader polls for exactly this |
| ddr.upctl_044, publ_004 | 0 | hardware self-clear | nonessential | POWCTL / PIR triggers |
| ddr.publ_024 | ACIOCR bits 13, 24, 25 | unresolved | bootloader | INI value written; physical differs |
| ddr.publ_240, 280 | 0x90e80 / 0 | reset/ROM state | bootloader | `prev & ~1` from an unknown seed; matches DX0/1 0x90e81 |
| ddr.dmm_00 | +bit 11 | reset/ROM state | bootloader | RMW-only register |
| ddr.dmm_24, dmm_88 | 0 / written | unresolved | bootloader | possible self-clearing handshake |
| de.r0100 | FCR bit 29 clear | hardware self-clear | diagnostic reliability | vendor driver polls FCR |
| de.r0400 | CSC 7/7/0x80 | reset state | diagnostic reliability | U-Boot RMW preserves bits 19:4; format 1 equal |
| de.r1000 | +bit 4 | reset state | nonessential | U-Boot RMW of bits 2:0 only |
| i2c1.cmd, datcnt | 0x0f35/2 / 0x8c03/0 | **model defect** | diagnostic reliability | expectation export (B4); sampled before diag-2's first I2C access |

No reference model was changed. The proposed corrections are a strap-high input, measured reset seeds, self-clearing trigger bits, and exporting device-model registers in `baremetal/diag/handoff.py`. They change committed identities or PR #11 expectations, so they are recorded for a versioned evidence change instead of being tuned in.

## D. Recommended Linux architecture

| Item | Decision | Evidence |
|---|---|---|
| Kernel | Linux v6.12 `adc218676eef25575469234709c2d87185ca223a`, LLVM 18 (`ARCH=arm LLVM=1`) | [contract](../specifications/linux-bringup-contract.json) |
| Architecture | ARMv7-A, `ARCH_MULTI_V7` + `ARCH_ACTIONS` (only non-test route to `OWL_TIMER`), VFP/NEON, `AUTO_ZRELADDR`, gzip zImage | [fragment](../linux/config/atm7039s-bringup.config), [policy](../linux/config/kconfig-policy.json) |
| CPU policy | `CONFIG_SMP` off; DT describes all four A9s with no enable-method | SCU/MPIDR state (OBS-003) |
| Interrupts | upstream `irq-gic`, Secure, Group 0 delivered as IRQ | [compatibility](../evidence/linux/subsystem-compatibility.json) |
| Timer | `timer-owl`: T0 clocksource + sched_clock, T1 clock event (SPI 11), fixed `hosc` 24 MHz (**nominal**). Fallback: global timer only once PERIPHCLK is known | vendor timer-owl.c; OBS-003 T0 advancing |
| Cache | PL310 left disabled and untouched (no node; generic machine never calls `l2x0_of_init`) | upstream irq.c / cache-l2x0.c |
| Memory | Framebuffer `[0x0fc00000, 0x0fd2c000)` **no-map**; kinfo `[0x0fb00000, 0x0fc00000)` reserved (first experiment only); U-Boot memory reclaimed | [memory layout](../specifications/linux-memory-layout.json) |
| Framebuffer | `/chosen/framebuffer@fc00000` simple-framebuffer, 640×480, stride 2560, `a8r8g8b8`, `memory-region`; simplefb + fbcon; no DRM | DE VIDEO0 BA0/format (phys); simplefb.c |
| Clocks | no clock/reset/power-domain node or driver; only `fixed-clock`; `clk_ignore_unused` kept but inert | [hardware-access policy](../specifications/linux-hardware-access-policy.json) |
| Device tree | [atm7039s-rg35xx.dts](../linux/dts/atm7039s-rg35xx.dts), node `/memory` (not `/memory@0`, for U-Boot) | dtc 1.7.0; `tools/linux_dt_check.py` |
| Root filesystem | initramfs only (gzip newc cpio in a legacy RAM-disk uImage at 0x02000000) | U-Boot bootm path |
| Command line | `uEnv.txt`: `console=tty0 clk_ignore_unused rdinit=/init loglevel=8 panic=0` (U-Boot prepends `console=ttyS3`) | emulated acceptance |
| Diagnostics | framebuffer markers CP0–CP4 before fbcon; on-screen log; userspace diagnostic and optical export (Part 3) | [checkpoints](../specifications/linux-boot-checkpoints.json) |

**ARM entry compliance:** all 24 rows of the [compliance matrix](../evidence/linux/arm-entry-compliance.json) comply. r1 = 0 is harmless: `__vet_atags` accepts the FDT in r2, `setup_arch()` selects the machine by DT compatible (or the generic DT machine), and r1 is consulted only when no FDT is found. A DMA caveat remains: the masters that were not sampled at the exact boundary.

**Decompressor placement:** the zImage runs in place at 0x8000 and always relocates itself above the decompressed image. The page directory sits at 0x4000, overlapping the dead uImage header. The kernel image plus BSS, and separately the relocated decompressor (zImage + allowance + 64 KiB malloc), must end below the initrd at 0x02000000. The initrd must end below the DTB at 0x03800000. `tools/linux_memory_layout.py` reads the real sizes from the zImage header table (`_kernel_bss_size`, `MALLOC_SIZE`, inflated size). The old 31.9 MiB "combined budget" is replaced by these per-phase rules.

**Hardware never touched:** DDR/PHY/DMM, CMU, SPS, GPIO/pinmux, display engine and LCD registers, PL310, SCU, TWD and global timer, watchdogs, I2C/PMIC, MMC, DMA, UART, USB, audio, GPU. Linux writes only CP15/VFP, the GIC, Owl T0/T1 and RAM it owns (framebuffer pixels through simplefb).

**Framebuffer:** physically demonstrated: base, 640×480, stride 2560, scanout persistence, and colours for pixels with 0xFF in d[31:24]. Source-derived: format field 1 = 32-bit ARGB/XRGB, a neutral colour-space configuration, and the path enabled with its configuration committed (FCR cleared). Inferred: that the alpha byte matters, so `a8r8g8b8` makes simplefb write opaque alpha. fbcon clears the screen when it takes over. Before the MMU is on, markers use physical stores. Once caches are on, markers need a clean+DSB or an uncached mapping. The PR #11 bare-metal drawing code cannot be called unchanged after the kernel enables its MMU.

## E. Remaining blockers

* **Offline development (writing or compiling the kernel):** none.
* **Firmware-backed acceptance:** none. The candidate DTB is accepted; Part 2 reruns the check with the real uImage and ramdisk.
* **Approving a physical run:** **PB-1**, early-hang recovery without powered card removal. The 8 s PMIC long-press is a reset (SYS_CTL2 0x2680), the restart boots the same experiment again, and the original U-Boot has no `i2c`/`gpio` commands that `uEnv.txt` could use to detect a post-reset boot. Changing the long-press bits would persist (nothing in the boot chain writes them) and is excluded. Candidates for Part 3 review: a pre-kernel recovery stage (needs a reliable post-reset discriminator; SYS_CTL1 bit 6 is already set on a normal power-on), a kernel deadline power-down (covers hangs after timers only), or a measured battery-depletion procedure. Also required: review of the userspace power-down, and an owner-approved plan.
* **Physical milestones:** absolute timer frequency (timekeeping correctness) and residual DMA from unsampled masters.

## F. Implementation inventory

* **Tools:** [physical_evidence.py](../tools/physical_evidence.py) (independent parser, validator, comparison reproduction, generator), [physical_reconciliation.py](../tools/physical_reconciliation.py) (snapshot, discrepancies, regions), [fdt_tool.py](../tools/fdt_tool.py) (FDT parse, validate, semantic and binary diff), [linux_uboot_acceptance.py](../tools/linux_uboot_acceptance.py) (firmware-backed baseline attribution and candidate DTB acceptance with uImage/DTB/uEnv overlays), [linux_memory_layout.py](../tools/linux_memory_layout.py), [linux_dt_check.py](../tools/linux_dt_check.py), [linux_kconfig_check.py](../tools/linux_kconfig_check.py), [timer_wrap.py](../tools/timer_wrap.py).
* **Evidence:** [physical-handoff-snapshot.json](../evidence/hardware/physical-handoff-snapshot.json) (662 entries + 5 repeats, stage-ordered), [physical-discrepancy-analysis.json](../evidence/hardware/physical-discrepancy-analysis.json), [physical-memory-region-comparison.json](../evidence/hardware/physical-memory-region-comparison.json), [firmware-attribution.json](../evidence/hardware/firmware-attribution.json), [arm-entry-compliance.json](../evidence/linux/arm-entry-compliance.json), [subsystem-compatibility.json](../evidence/linux/subsystem-compatibility.json).
* **Specifications:** [contract](../specifications/linux-bringup-contract.json), [memory layout](../specifications/linux-memory-layout.json), [hardware-access policy](../specifications/linux-hardware-access-policy.json), [checkpoints/termination](../specifications/linux-boot-checkpoints.json), [readiness](../specifications/linux-bringup-readiness.json).
* **Linux foundation:** [linux/](../linux/README.md) (DTS, dtsi, Kconfig fragment and policy, uEnv.txt).
* **Tests:** [tests/test_linux_bringup.py](../tests/test_linux_bringup.py), 54 tests with negative controls: corrupted, truncated and foreign captures, duplicate samples, out-of-inventory indices, blob CRC, tampered published text, missing blobs, wrong inventory, malformed FDTs, unsafe layouts (kernel/initrd/DTB overlap, decompressor space, overflow, misalignment, missing no-map, uncovered reservation), forbidden DT compatibles and properties, bad interrupts, framebuffer mismatch, forbidden or unknown Kconfig symbols, unreviewed auto-enabled drivers, counter wrap/stop.
* **Infrastructure:** component `linux-bringup` in [research-validation-dependencies.json](../specifications/research-validation-dependencies.json); CI gets full history, dtc, the PR #12 validators, and a `linux-kconfig` job that resolves the fragment against the pinned source.

## G. Verification

| Command | Result |
|---|---|
| `python tools/physical_evidence.py validate` | 46/46 checks PASS |
| `python tools/physical_evidence.py generate --check` | committed evidence current |
| `python tools/linux_dt_check.py` | PASS; DTB 1,929 bytes, SHA-256 `e23fdaa6b9ec43581b9c1af574f1d3f7994b3332b2ed65c1f7355f321a550391` (dtc 1.7.0; one expected `/memory` unit-address warning) |
| `python tools/linux_kconfig_check.py resolve --linux-src <v6.12>` | PASS (revision matches; 89 automatically enabled symbols, hardware-facing ones reviewed) |
| `python tools/linux_memory_layout.py validate` | PASS **with planning estimates only** (labelled; not an artifact check) |
| `python tools/linux_uboot_acceptance.py … baseline` (Koriki v1.0 `d5bd3007…`) | entry reached, 0 guard violations, final DTB `978a127d…` = committed expectation (exec) |
| `python tools/linux_uboot_acceptance.py … candidate --uenv linux/boot/uEnv.txt` | ACCEPTED, 12/12 checks; final DTB `601a5abd…` (exec) |
| `python -m unittest tests.test_linux_bringup` | 54 tests OK (with `ATM7039S_LINUX_SRC` set; without it, 1 skip, reported) |
| Repository validation | see the PR description (`validate_research.py quick`, `affected --base origin/main`) |

The rebuild of `dd14f99` reproduced image `6c0ffd94…`. Inputs: capture `03f683c6…`, the five region hashes in the snapshot, and Linux `adc218676eef25575469234709c2d87185ca223a` (fetched by exact object).

## H. Part 2 handoff

1. **Acquire** Linux `adc218676eef25575469234709c2d87185ca223a` by exact object fetch, and record clang, ld.lld, dtc and host versions.
2. **Configure** with `KCONFIG_ALLCONFIG=linux/config/atm7039s-bringup.config allnoconfig` (ARCH=arm LLVM=1). Then run `tools/linux_kconfig_check.py check --config .config` on the configuration actually built.
3. **Device tree:** compile `linux/dts/atm7039s-rg35xx.dts` with dtc and run `tools/linux_dt_check.py --dtb`.
4. **Source adaptations:** none required for the first boot (upstream drivers only). Part 3 adds the marker hooks.
5. **Images:** a gzip zImage wrapped in a legacy uImage (`-A arm -O linux -T kernel -C none -a 0x8000 -e 0x8000`), and a static userspace (BusyBox or equivalent) as a gzip newc cpio wrapped in a legacy RAM-disk uImage (`-T ramdisk -C none`). Write a manifest with every hash.
6. **Memory constraints:** `tools/linux_memory_layout.py validate --zimage zImage --initrd <ramdisk> --dtb <dtb>` must PASS with no estimates.
7. **Firmware-backed acceptance:** `tools/linux_uboot_acceptance.py candidate` with the real uImage, ramdisk.img (add a `--ramdisk` overlay), DTB and uEnv.txt.
8. **Track:** PB-1; the timer rate; DMA masters; the proposed model corrections; the experimental compatibles; the kinfo reservation (reclaim candidate); the alpha-byte inference.

## I. Significance

For **modern Linux**, the first kernel can now be built against a fixed, checked description. It touches only the CPU, the GIC, one timer and RAM, keeps the proven display path, and has explicit memory, command-line and termination rules. Every input is checked by a tool with negative controls.

For the **independent bootloader**, the reconciliation separates what the original chain writes from what the Boot ROM or the reset state provides: clock gates, reset releases, pad pulls and pin muxes, DXnGCR/DMM seeds and DE CSC defaults. It also physically confirms the boot-code-2 handshake and identifies self-clearing DDR and display triggers. These end states are targets to understand, not values to copy; none is a safe-write authorization.
