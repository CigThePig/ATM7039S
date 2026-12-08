# Modern Linux bring-up readiness (handoff to PR #11)

> Current PR #12 status and roadmap are in the [Linux development baseline](../linux/README.md). The following PR #10 handoff and Part 1–3 updates are historical. OBS-007 subsequently demonstrated physical Linux boot; the new experiments have their own recovery and artifact prerequisites.

This handoff was prepared at the foundational research closeout. The [Linux baseline](../linux/README.md) tracks current development. The assignment proposed at the time was **PR #11: Experimental Modern Linux Bring-Up** on branch `modern-linux-bringup`. It first keeps the existing boot chain (path 1) while a minimal modern kernel, board DT and initramfs are developed. The independent bootloader (path 2) remains a separate primary objective. Nothing here was tested on hardware.

**Decision: ready to begin implementation, with explicitly identified preliminary requirements (§6).** No essential prerequisite is missing. The main preliminary requirement is an observable diagnostic channel on the spare card before the first kernel attempt: UART access is unverified.

> **PR #12 part 1 update (offline):** the physical PR #11 evidence is reconciled and the first experiment is specified in [linux-implementation-foundation.md](linux-implementation-foundation.md) (configuration, DTS, memory rules, hardware-access policy, checkpoints). Superseded here: the diagnostic channel is the inherited framebuffer (§6.1 option c, simplefb + fbcon, `console=tty0`); the 31.9 MiB combined budget (§3) is replaced by per-phase decompressor rules (`tools/linux_memory_layout.py`); r1 = 0 is confirmed harmless for a DT boot (§4); the first kernel is uniprocessor with no clock, pinctrl, UART or MMC driver (§7.2 is narrowed accordingly). New physical-execution blocker: early-hang recovery without powered card removal (PB-1).

> **PR #12 part 2 update (offline):** the first reproducible image set is built and validated against the original firmware, and its decompressor and early kernel execute offline up to `init_IRQ`: [linux-kernel-construction.md](linux-kernel-construction.md). PB-1 remains open; the images are not approved for physical execution.

> **PR #12 part 3 update (offline):** a bare-metal recovery stage now precedes Linux on every experimental boot (default PMIC power-down; Linux only after a fresh power-key press; a PMIC long-press reset re-enters it), with four isolated profiles R/L0/L1/L2, kernel checkpoints, a same-boot diagnostic record and Linux termination: [recovery-and-instrumented-linux.md](recovery-and-instrumented-linux.md). PB-1: recovery implemented and validated offline; **physical qualification pending** (Part 4 experiment A). Nothing is approved for physical execution.

## 1. Target

| Item | Value | Evidence |
|---|---|---|
| Device | Original Anbernic RG35XX (2022–2023), not the Plus/H/SP/2024 models | ID-001..003 |
| SoC | Actions ATM7039S: four Cortex-A9 r4p1 cores (part `0xc09`, NEON, VFPv3), GIC, PL310 L2, SGX544 rev 115 | Physically observed: OBS-001 (`/proc/cpuinfo`, `pvrsrvkm`) |
| Architecture | ARMv7-A, AArch32 only; no virtualization extensions, so the kernel is entered in SVC | OBS-001; ARM |
| Memory | 256 MiB DDR3 (stock loader: 468 MHz, banner `1cs, x16bus`); `/memory = <0 0x10000000>` | OBS-001; executed loader |
| Stock kernel | Vendor Linux 3.10.37 (`Linux-3.10.37` uImage), zImage, DT `actions,gs705a`/`actions,atm7059a` | Firmware files; BOOT-017 |
| Boot medium | microSD in TF1 = SD2 controller `0xb0238000`; Linux sees it as `mmcblk0` | OBS-001 |
| Console | Kernel console `ttyS3` (UART3 at `0xb0126000`, 115200, configured by the loader) | OBS-001 cmdline; UART-004 |

**ATM7039S vs. S500.** Upstream Linux supports the related Actions S500 (`arch/arm/boot/dts/actions/owl-s500*.dtsi`, `owl-uart`, `owl-mmc`, `owl-dma`, `pinctrl-s500`, `clk/actions/owl-s500.c`, `owl-sps`, `timer-owl`). Base addresses and interrupt tuples of most blocks match the RG35XX vendor DT, but **matching addresses do not prove register-level compatibility** ([linux-compatibility](linux-compatibility.md)). Treat every S500 driver as a candidate to verify, not as known to work.

## 2. Existing boot path (path 1)

1. ROM → loader (DRAM init) → app.bin → vendor U-Boot 2015.04 at `0x05000040`, relocated to `0x0ff05000`.
2. U-Boot runs `run emmcboot`: `fatload mmc 1:1 0x04400000 uEnv.txt`, `env import -t`, `run uenvcmd`, optional `boot.scr`, then `fatload` of `uImage` → `0x7fc0`, `ramdisk.img` → `0x1ffffc0`, `kernel.dtb` → `0x03800000`, and `bootm 0x7fc0 0x1ffffc0 0x03800000`.
3. Accepted formats: a legacy uImage kernel (`-A arm -O linux -T kernel -C none -a 0x8000 -e 0x8000`; CRC32 verified) and a legacy RAM-disk uImage (`-T ramdisk`). `bootm` needs all three files, so a minimal initramfs packed as a RAM-disk uImage is the natural first root. FIT images were not observed and must not be assumed.
4. U-Boot edits the supplied DT in place (≤ `0x3000` growth): `/memory`, `/chosen` `bootargs` and initrd bounds, and the reservation map. The vendor `owl_boot_fdt_setup` rewrites `bootargs` to `console=ttyS3 <uEnv bootargs> androidboot.dvfslevel=0x705x [allenS500=1] androidboot.bootdev=sd boot_dev=sd2`. A modern kernel should tolerate or ignore the vendor tokens.
5. The `uEnv.txt` `bootargs`/`uenvcmd` variables are the supported customization hooks. `uenvcmd` runs before the default loads.

The complete handoff state is in the [contract summary](../docs/bootloader-initialization-contract.md#0-implementation-summary-pr-10-closeout) §0.2–§0.4. It is reproduced by continuous original execution from checkpoint I to the first kernel instruction ([evidence](../evidence/firmware/uboot-linux-handoff.json)).

## 3. Practical placement for a modern kernel on path 1

* The zImage is used in place at `0x8000`. The **decompressed kernel plus the zImage plus about 64 KiB** must stay below the initrd at `0x1ffffc0`: a combined budget of about 31.9 MiB. The stock kernel uses about 16.4 MiB of it. A modern `multi_v7`-style kernel can exceed this; build a trimmed configuration, or move the loads in `uenvcmd`.
* The initrd payload starts at `0x02000000`. The DT is at `0x03800000`; keep the DT below about `0x1000` bytes short of `0x3000` growth.
* The kernel page table occupies `[0x4000, 0x8000)`. Keep `TEXT_OFFSET` at `0x8000` (ARM default).
* Reserve memory in the DT only for regions the new kernel's drivers actually need. The vendor kinfo/framebuffer carve-outs at `0x0fb00000`–`0x10000000` matter only if a framebuffer driver scans out from them.

## 4. Linux entry requirements

Upstream `Documentation/arch/arm/booting.rst` at the pinned revision `adc21867` and the observed stock handoff are compared in contract §0.3. A modern kernel receives r0 = 0, r1 = 0 (upstream recommends all ones for DT-only machines but does not require it) and r2 = `0x03800000`. It is entered in SVC/A32 with IRQ/FIQ masked, MMU and caches off. Upstream asks the bootloader to quiesce DMA-capable devices. The model shows no pending DMA at the entry, but the physical controller state is unverified.

## 5. Hardware state inherited from the stock chain

DRAM is initialized and trained. Clocks for CPU, DDR, UART3, timer and SD2 are set. UART3 is enabled at 115200. The GIC control words are written, and CPU interrupts are masked. The SD2 controller is configured after the last read. Only core 0 runs. A U-Boot splash framebuffer may be scanning out. For the first boot, keep `clk_ignore_unused` (already in the stock bootargs) so the kernel does not gate inherited clocks. See contract §0.2 for evidence classes.

## 6. Blockers and assumptions

**Confirmed blockers: none.**

**Preliminary requirements (resolve at the start of PR #11):**

1. **Diagnostic channel.** External UART pads and voltage are **unverified**. Options, in order of increasing hardware effort:
   * (a) An initramfs that writes a log to the FAT boot partition and powers off or halts. It works without any new driver beyond MMC/FAT, but needs MMC working.
   * (b) `pstore/ramoops` in a DT-reserved region, read back after a warm reboot into the stock system. It depends on DRAM retention across a warm reset, which is unverified.
   * (c) A `simple-framebuffer` on the U-Boot splash framebuffer (`0x0fc00000`, 640×480, 32 bpp) with fbcon. It works only if the scanout set up by U-Boot persists; the scanout format must be confirmed.
   * (d) `earlycon` on UART3, once physical access to the pads has been established safely and approved.
2. **Kernel build reproducibility.** Pin the kernel revision, toolchain and configuration. Earlier build attempts recorded toolchain blockers ([build-reproduction](build-reproduction.md)).
3. **Spare-media procedure.** Use a spare microSD card only and keep the known-good card untouched ([spare-card-risk](spare-card-risk.md)). Never write internal storage intentionally. Check that the SFVD marker is present so app.bin does not rewrite `bootloader.ini` (BOOT-014; `boot_chain.py sfvd`).

**Likely blockers (expected during implementation):**

* Clock controller differences between ATM7039S and S500 (`owl-s500` CMU), and the recorded UART divisor contradiction.
* The timer: the private timer/watchdog resource layout differs from the S500 DT.
* SMP bring-up: start with `nosmp` or `maxcpus=1`, then the S500 SMP enable method.
* MMC DMA routing and timing for the root filesystem.
* PMIC (ATC2603C) regulator control: no writes until reviewed.

**Physical measurements still needed:** UART pads and levels; ~~whether display scanout persists~~ (yes on one unit: [first bare-metal payload](bare-metal-first-payload.md), 2026-12-01); DRAM retention on warm reset (for pstore); PMIC rails before any DVFS work; ROM entry state (path 2 only).

**Performed successfully (PR #11 part 2):** the [diag-2 runtime](bare-metal-diagnostic-runtime.md) captures, in one session, the physical Linux-entry state (R0–R2, CPSR, SCTLR, VBAR, ACTLR, security state), the final DTB after U-Boot fixups, GIC/DMA/SD quiescence, display scanout registers for a `simple-framebuffer` node, the clock tree, the final DRAM controller and PHY training registers, PL310 configuration and PMIC regulator/power-key configuration (readback only). A reviewed PMIC power-down ([power report](power-management-shutdown.md)) gives a stop method that also matches what a modern kernel's `atc260x-poweroff` driver does. [Physical closeout](../baremetal/physical/2026-12-01/diag2-results.md) records the 667 successful measurements, verified optical capture and operator-observed automatic shutdown. Entry R0–R12, CPSR, SCTLR and framebuffer location match the reference. Four sampled DMA start registers were zero; this is not proof of quiescence of all DMA masters at handoff. The final DTB bootargs differ (`allenS500=1` present); 26 unexpected scalar differences are retained for review. Prioritize the inherited framebuffer channel for the next modern Linux experiment; actual Linux console and driver compatibility remain untested.

**Assumptions to test during implementation:** S500 GIC, timer and UART drivers work unchanged on ATM7039S; the vendor DT fixups accept a modern DT (`owl_boot_fdt_setup` edits only `/chosen`); the kernel tolerates r1 = 0; 256 MiB at `[0, 0x10000000)` is usable apart from the kernel's own reservations.

**Nonessential unknowns (deferred):** the HDMI/DDC path (U-Boot stops at an unmodeled I2C2 read when HDMI hot-plug is present), full PMIC emulation, ROM internals, GPU/codec reverse engineering and the reason for the `read SN failed` message.

## 7. Initial functional target (PR #11 milestone 1)

1. A reproducibly built modern ARM kernel (pinned revision, configuration and toolchain).
2. A minimal board DT derived from `owl-s500` with memory, GIC, timer, UART3, SD2 and the CPUs.
3. A minimal BusyBox initramfs packed as a legacy RAM-disk uImage.
4. Loading through the unmodified stock chain from a spare card (`uImage`, `ramdisk.img`, `kernel.dtb`, `uEnv.txt`).
5. Observable execution through one channel from §6.1.
6. Then progress toward an MMC root filesystem and an interactive shell.

Not required for milestone 1: GPU acceleration, graphics, audio, complete power management, every interface, OpenOyster, or removing proprietary boot components.

## 8. Prior work to reuse

* The boot contract and its implementation summary: [docs/bootloader-initialization-contract.md](../docs/bootloader-initialization-contract.md).
* Driver mapping: [reports/linux-compatibility.md](linux-compatibility.md).
* The vendor kernel source pins (`s500_kernel`, `evidence/sources.json`) and upstream Linux pinned at `adc21867` (v6.12).
* The executed handoff reference: [uboot-linux-handoff.json](../evidence/firmware/uboot-linux-handoff.json).
* The memory layout: [docs/boot-memory-layout.md](../docs/boot-memory-layout.md).
* Physical observation OBS-001: [v3-first-hardware-capture](v3-first-hardware-capture.md).
* The optimization register: [docs/optimization-opportunities.md](../docs/optimization-opportunities.md).
* Spare-card procedure and risks: [spare-card-risk](spare-card-risk.md), [hardware-validation-plan](hardware-validation-plan.md).
