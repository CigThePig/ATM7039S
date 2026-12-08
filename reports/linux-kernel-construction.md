# Reproducible Linux kernel construction

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

**Status at the time of this report: complete offline work for Part 2. No physical experiment was run or authorized. The image set is a development artifact and is NOT APPROVED FOR PHYSICAL EXECUTION: PB-1 (early-hang recovery without powered card removal) is unresolved.** Part 1: [linux-implementation-foundation.md](linux-implementation-foundation.md).

Evidence classes (AGENTS.md): *phys* (physical capture OBS-003), *exec* (original Koriki v1.0 firmware instructions under the PR #10 models), **linux-exec** (instructions of the compiled Linux image executed by the Unicorn ARM core, continuing the *exec* state), **generic** (QEMU vexpress-a9: same binaries, different machine and device tree), *static* (inspection of build outputs), *upstream* (Linux v6.12 source), *derived*, *hyp*.

| Part | Scope | State |
|---|---|---|
| 1 | Physical evidence reconciliation and Linux implementation preparation | complete |
| 2 | Reproducible kernel, initramfs and image construction; firmware-backed validation | **this report** |
| 3 | Recovery stage, instrumented boot diagnostics, physical test preparation | complete offline: [recovery-and-instrumented-linux.md](recovery-and-instrumented-linux.md) |
| 4 | Approved physical Linux boot and evidence reconciliation | not started |

## 1. Summary

The project now has its first real modern Linux image set for the original RG35XX: a Linux 6.12 zImage, a 12 KiB initramfs, the Part 1 device tree and boot environment, packaged exactly as the original U-Boot expects. One command builds it from pinned inputs; two independent clean builds are **bit-for-bit identical** in every output.

| Boot file | Bytes | SHA-256 |
|---|---:|---|
| `uImage` (legacy kernel, load = entry = 0x8000) | 1,060,680 | `4ea37b65849e653887bf44f8a064d4e0480d404d4c4d8dcf8de2c340ac7d8717` |
| `ramdisk.img` (legacy RAM disk, newc in a stored-block gzip member) | 12,199 | `91b8a281fd2c54c8f26e2d600bf6de0134047ba4a86bfd1370f99fe454a94d74` |
| `kernel.dtb` | 1,929 | `e23fdaa6b9ec43581b9c1af574f1d3f7994b3332b2ed65c1f7355f321a550391` (identical to Part 1) |
| `uEnv.txt` | 206 | `a6ccc69c41275fe0ca9d5daa3ea730460caee67904d79c1b9784a8d5e34665c1` (identical to Part 1) |

Build identity **`l2-2fcc3f8ea0bac`**; kernel release `6.12.0-atm7039s-exp`. Full identities: [part2-build-manifest.json](../evidence/linux/part2-build-manifest.json).

**Deepest independently verified execution milestone (linux-exec):** continuing the *same* guarded execution in which the original Koriki v1.0 U-Boot loaded, verified and booted these files, the real decompressor relocated itself to the address predicted beforehand by the memory model, inflated a kernel byte-identical to `arch/arm/boot/Image`, entered it with r0 = 0 and r2 = DTB, and the kernel turned on its MMU and ran `start_kernel` through `setup_arch`, `paging_init`, `unflatten_device_tree`, `mm_core_init` and `sched_init` to the entry of **`init_IRQ`**, the planned stop before the first interrupt-controller access. It wrote nothing into the DTB, initrd, framebuffer or kinfo regions and made no MMIO, I2C or GPIO access. Its own printk log, decoded from emulated memory, shows the device tree, memory map and reservations parsed as designed. **This is not a Linux boot**, and it ran on Unicorn's CPU model (MIDR `0x412fc0f1`, a Cortex-A15 identity), not on a physically identified Cortex-A9.

Separately, in generic ARM emulation (QEMU, a different machine and DT; **not ATM7039S validation**), the same zImage and initramfs boot to `/init`, which runs its report, draws the CP9 marker pixel-exactly through `/dev/fb0` and keeps a 10 s heartbeat with advancing timer interrupts.

## 2. What was implemented

| Item | Location |
|---|---|
| Pinned inputs (source commit and tree, toolchain identity and apt versions, reproducibility environment, init flags) | [linux/build-lock.json](../linux/build-lock.json) |
| Single build entry point: `build`, `fetch`, `verify`, `compare`, `check-reference`, `toolchain` | [tools/linux_build.py](../tools/linux_build.py) |
| Minimal `/init` (nolibc, static) and the complete initramfs definition | [linux/initramfs/init.c](../linux/initramfs/init.c), [contents.json](../linux/initramfs/contents.json) |
| Deterministic newc/gzip writer, parser and validator | [tools/initramfs.py](../tools/initramfs.py) |
| Legacy U-Boot image writer/parser/checker (kernel and RAM-disk profiles; byte-identical to `mkimage`) | [tools/legacy_uimage.py](../tools/legacy_uimage.py) |
| zImage / Image / vmlinux / decompressor inspection | [tools/linux_artifacts.py](../tools/linux_artifacts.py) |
| Exact decompressor relocation in the memory model | [tools/linux_memory_layout.py](../tools/linux_memory_layout.py) `--decompressor-elf` |
| Firmware-backed acceptance with the real image set, real-artifact checks, negative-control suite, continuation into Linux | [tools/linux_uboot_acceptance.py](../tools/linux_uboot_acceptance.py) `candidate`/`suite`, [tools/linux_offline_execution.py](../tools/linux_offline_execution.py) |
| printk ring-buffer decoder (kernel log without any console driver) | [tools/linux_printk.py](../tools/linux_printk.py) |
| Generic ARM emulation (separately identified DT) | [tools/linux_generic_emulation.py](../tools/linux_generic_emulation.py), [linux/emulation/qemu-vexpress-a9.dts](../linux/emulation/qemu-vexpress-a9.dts) |
| Tests (33, with negative controls) | [tests/test_linux_part2.py](../tests/test_linux_part2.py) |
| CI job `linux-build` (two clean builds, comparison with the committed reference, tests, generic emulation, artifact upload) | [.github/workflows/validate.yml](../.github/workflows/validate.yml) |
| Evidence | [part2-build-manifest](../evidence/linux/part2-build-manifest.json), [part2-reproducibility](../evidence/linux/part2-reproducibility.json), [part2-firmware-acceptance](../evidence/linux/part2-firmware-acceptance.json), [part2-generic-emulation](../evidence/linux/part2-generic-emulation.json) |

Workflow:

```sh
python tools/linux_build.py build --clean          # fetch (exact object, verified), configure, compile, package, validate; ~1-2 min
python tools/linux_build.py verify                  # re-validate build/linux against its manifest
python tools/linux_build.py check-reference         # compare with the committed reference build
python tools/linux_uboot_acceptance.py --firmware-dir FW suite --image build/linux/boot/uImage \
    --dtb build/linux/boot/kernel.dtb --uenv build/linux/boot/uEnv.txt --ramdisk build/linux/boot/ramdisk.img \
    --kbuild build/linux/kernel --continue-into-linux --deep             # ~2 min, needs Koriki v1.0
python tools/linux_generic_emulation.py run         # generic ARM only; ~25 s
```

Every stage prints its number, name and elapsed time and writes `build/linux/logs/<stage>.log`; long commands print periodic activity lines. `BUILD-INCOMPLETE` marks an interrupted or failed build and `verify` refuses it. The kernel object directory is kept for incremental rebuilds; `--clean` removes it. Nothing on the host is modified beyond the output and cache directories under `build/` (git-ignored).

## 3. Source identities

| Input | Identity | Class |
|---|---|---|
| Linux | `torvalds/linux` `adc218676eef25575469234709c2d87185ca223a` (v6.12), tree `ac4266ccaf1cf79e8fb22ad3e0d86deac358ffb9`; fetched by exact object; commit, tree and clean worktree verified before every build | upstream |
| Patches | **none**: the first image set is unmodified upstream source | static |
| Userspace | `linux/initramfs/init.c` against `tools/include/nolibc` and the UAPI headers (`make headers`) of the same Linux commit | static |
| Configuration | `linux/config/atm7039s-bringup.config` resolved with `allnoconfig`; the compiled `.config` (1,566 lines) passes the policy | static |

**Userspace choice.** BusyBox was not used. The first experiment has no input device, UART or storage, so a shell and a utility suite cannot be used on the device. A single static diagnostic `/init` compiled from the already pinned kernel tree (nolibc, LGPL-2.1 OR MIT) with the already pinned clang adds no source revision and no toolchain (no C library, no GCC) to the reproducibility surface. It is 11,048 bytes; the archive is 12,112 bytes of cpio in a 12,135-byte gzip member.

## 4. Build environment and reproducibility

Toolchain (Ubuntu 24.04 packages, identity enforced by the build): clang/LLD/LLVM 18.1.3 (`1:18.1.3-1ubuntu1`), dtc 1.7.0 (`1.7.0-2build1`), GNU Make 4.3, flex 2.6.4, bison 3.8.2, bc 1.07.1; Python (no compressor is used: see below). A toolchain mismatch stops the build unless `--allow-toolchain-mismatch` is given, which records the difference in the manifest. No container image is pinned: Docker was not available on the development host, and the GitHub `ubuntu-24.04` runner with the same apt versions is the second reference environment.

Nondeterminism controls: `KBUILD_BUILD_TIMESTAMP` (pinned commit time), `KBUILD_BUILD_USER`/`HOST`, `KBUILD_BUILD_VERSION` = build identity, explicit `LOCALVERSION` (so `scripts/setlocalversion` never appends `+` depending on how the source was checked out), `SOURCE_DATE_EPOCH`, `LC_ALL=C`, `TZ=UTC`; out-of-tree build (no debug info, kbuild maps the source prefix); legacy image time 0; initramfs mtime 0, uid/gid 0, sorted entries, sequential inodes; gzip mtime 0 and no file name; `/init` linked with `--build-id=none` and `-fno-ident`; `RUSTC`, `BINDGEN` and `PAHOLE` pointed at nonexistent names, with the resolved toolchain-probe symbols checked before compiling; the initramfs gzip member uses stored deflate blocks.

**Cross-environment nondeterminism found and removed.** The first CI run (`46790237466`, build `l2-5196818d8e654`) built twice on a fresh runner: its two builds matched each other but differed from the reference here in `.config`, every kernel output and `initramfs.cpio.gz`, while `/init`, the cpio, the DTB and `uEnv.txt` matched. Causes: (1) Kconfig records host tool versions in `.config` even with Rust and BTF off (`CONFIG_RUSTC_VERSION=109700`, `RUSTC_LLVM_VERSION` from a `rustc` installed on this host), and `CONFIG_IKCONFIG` embeds `.config` in the kernel image; (2) the zlib-compressed gzip stream depended on the zlib build (Python 3.11 on the runner versus zlib 1.3 here). Fixes: the probe pinning above, and stored-block gzip, whose bytes follow from RFC 1951/1952 alone (the kernel inflates stored blocks; the archive grows from 5.5 KiB to 12 KiB, which is irrelevant to the layout). The local repeat build below ran with a `PATH` that hides the host `rustc`.

**Result (demonstrated):** two clean builds from **two separate source fetches in different directories**, different output directories and `-j4` versus `-j2` and a `PATH` without the host `rustc` produced identical bytes for all 14 compared outputs: the four boot files, `.config`, zImage, Image, vmlinux, System.map, the decompressor ELF, `/init`, the cpio, the gzip archive and the DTB ([part2-reproducibility.json](../evidence/linux/part2-reproducibility.json)). Not varied there: the host toolchain packages, host kernel and Python/zlib. The CI job repeats two clean builds on a fresh runner and compares them with the committed reference (`check-reference`); the outcome of that cross-environment comparison is recorded in the PR description, not claimed here.

## 5. Compiled kernel

* `make zImage` compiles with **0 compiler warnings**. The resolved `.config` passes `linux_kconfig_check`: every fragment assignment honoured, all required symbols `y`, no forbidden symbol, the 89 automatically enabled hardware-facing symbols reviewed.
* `.config`: 1,565 lines; `CONFIG_RUSTC_VERSION`, `RUSTC_LLVM_VERSION` and `PAHOLE_VERSION` are 0 and the clang/LLD versions are 180103 (checked).
* vmlinux: ELF32 LE ARM, EABI5, entry `stext` = `0xc0008000`, `swapper_pg_dir` = `0xc0004000`, BSS 181,768 bytes; kernel image + BSS ends at physical `0x00291968`.
* Image: 2,478,944 bytes = `_edata - _text`. zImage: 1,060,616 bytes; eight ARM NOPs then a branch; magic `0x016f2818`, start 0, end = file size; table TEXT_OFFSET `0x8000`, `_kernel_bss_size` = vmlinux BSS, MALLOC_SIZE 64 KiB; one gzip member whose decompressed bytes **equal Image** and whose ISIZE (read by head.S at `input_data_end - 4`) is 2,478,944.
* Decompressor ELF (linked at 0): `restart` 0xdc, `reloc_code_end` 0x930, `_edata` = zImage size, `.stack` end 0x103f20.

**Part 1 defect corrected: `CONFIG_FB_DEVICE`.** In v6.12 `/dev/fb*` needs `FB_DEVICE`, which defaults to `FB` but is forced off by `allnoconfig`. The Part 1 fragment therefore produced no `/dev/fb0`, so neither the `/init` marker nor the Part 3 diagnostic (`specifications/linux-boot-checkpoints.json`: "mmap of /dev/fb0") could reach the framebuffer. Found by the generic emulation (`/dev/fb0: absent`). Added to the fragment and to `required_y`; it adds a character-device interface and no hardware access.

## 6. Device tree, boot environment and `/init`

The Part 1 DTS compiles to the same 1,929-byte blob (`e23fdaa6…`), passes `linux_dt_check` (hardware-access policy, `/memory` exact name, simple-framebuffer, reservations, growth window) and is unchanged. `uEnv.txt` is unchanged; the effective command line after the original firmware's fixups (*exec*) is `console=ttyS3 console=tty0 clk_ignore_unused rdinit=/init loglevel=8 panic=0 androidboot.dvfslevel=0x705x androidboot.bootdev=sd boot_dev=sd2` (the model's strap is low, so no `allenS500=1`; the physical unit would add it, Part 1 B1).

`/init` (CP9 and a small part of CP10): mounts devtmpfs, proc, sysfs and tmpfs; makes `/dev/console` stdio; writes `atm7039s-init: ATM7039S-USERSPACE-OK (CP9) build <id>` to the kernel log; prints the banner, build identity, `/proc/version`, command line, CPU, memory, interrupts, clocksource/clockevent, consoles, framebuffer geometry and `/dev`; draws the CP9 tile and checkpoint word (`0x41540009`) through `/dev/fb0` per the checkpoint specification; then prints `ATM7039S-HEARTBEAT n build <id> uptime … timer-irqs …` every 10 s and redraws the marker, forever. It performs no `/dev/mem`, PMIC, reboot or power-off operation; the device stays on (Part 2 does not claim a termination path).

Validated (static and generic): ELF32 ARM ET_EXEC, EABI5, hard-float ABI flag, no PT_INTERP/PT_DYNAMIC, entry in an executable segment, mode 0755, no host paths or credentials; the archive contains exactly `/dev` (+ `console` 5:1, `null` 1:3), `/init`, `/proc`, `/run`, `/sys`, `/tmp`, owned by root with mtime 0, sorted, readable by GNU cpio.

## 7. Memory placement (measured)

All sizes come from the artifacts; the decompressor relocation uses the exact head.S arithmetic on the decompressor ELF symbols (`tools/linux_memory_layout.py --decompressor-elf`). No planning estimate or allowance remains. Only `uboot_fdt_growth` is a derived bound (0x3000); the measured growth is 2,295 bytes (1,929 → 4,224, *exec*).

| Region | [start, end) | Live phases | Source |
|---|---|---|---|
| page directory (decompressor, then swapper_pg_dir) | 0x4000–0x8000 | relocate … running | upstream |
| zImage in place | 0x8000–0x10af08 | load, entry, relocate | measured |
| decompressor in-place BSS/stack | 0x10af08–0x10bf20 | relocate | measured (new region) |
| decompressed kernel | 0x8000–0x265360 | inflate … running | measured |
| kernel BSS | 0x265360–0x291968 | kernel_early, running | measured |
| relocated decompressor + stack + malloc | 0x265c00–0x379a60 | relocate, inflate | measured; **confirmed by execution** |
| initrd | 0x2000000–0x2002f67 | load … kernel_early | measured |
| DTB + growth window | 0x3800000–0x3803789 | all | measured + bound |
| kinfo / framebuffer | 0xfb00000–0xfc00000 / 0xfc00000–0xfd2c000 | all | phys |

Margins: kernel end → initrd **29.4 MiB**; relocated decompressor end → initrd **28.5 MiB**; initrd end → DTB **24.0 MiB**; DTB window end → U-Boot runtime 166 MiB; highest image end → kinfo 195 MiB. The relocated workspace overlaps the future kernel BSS, which is legitimate (different phases; BSS is cleared only after decompression) and is checked per phase. Negative controls (tests) reject a workspace that reaches the initrd while the kernel itself still fits, an initrd overlapping the DTB, and a decompressor ELF from a different build.

## 8. Firmware-backed acceptance (exec)

`tools/linux_uboot_acceptance.py suite` replays Koriki v1.0 SD2 (256 MiB) to checkpoint I once (fresh, verified against the committed record) and runs process-isolated branches (`tools/checkpoint_branch.py`). Only `/uImage`, `/ramdisk.img`, `/kernel.dtb` and `/uEnv.txt` are overlaid; every firmware instruction is original. [part2-firmware-acceptance.json](../evidence/linux/part2-firmware-acceptance.json):

* **Real image set: ACCEPTED, 25/25 checks, 0 guard violations.** U-Boot imports `uEnv.txt`, loads all three files, prints `Verifying Checksum ... OK` for the kernel and the RAM disk, boots the DTB in place, applies only the declared fixups (`/chosen` bootargs and initrd bounds, `/memory`, `/memreserve/`), preserves the framebuffer and reserved-memory nodes byte for byte, publishes initrd = [0x02000000, 0x02002f67) = the payload size and a matching `/memreserve/`, and enters 0x8000 with r0 = 0, r1 = 0, r2 = 0x03800000, CPSR 0x600001d3 (SVC, IRQ/FIQ masked, ARM), SCTLR 0x00c5087a (MMU and D-cache off). Both images are intact in memory at 0x7fc0 and 0x1ffffc0.
* **Negative controls, all rejected, five by the original firmware itself:** corrupted kernel payload → `Bad Data CRC`; corrupted kernel header → `Bad Header Checksum`; architecture x86 → `Unsupported Architecture 0x3`; corrupted RAM disk → `Ramdisk image is corrupt or invalid`; DTB with a bad magic → `Could not find a valid device tree`; load/entry 0x10000 → U-Boot copies and jumps (`Loading Kernel Image ... OK`), and the acceptance checks reject it (entry ≠ 0x8000, image not at 0x7fc0).
* The Part 1 results are reproduced by the refactored tool: baseline final DTB `978a127d…`, Part 1 candidate final DTB `601a5abd…`.

**Reaching the first Linux instruction is not equivalent to booting Linux.**

## 9. Offline Linux execution (linux-exec)

`--continue-into-linux --deep` resumes the same `ContinuationGuard` (execution, read, write, DMA, MMIO and exception bounds stay installed) through boundaries computed before execution ([tools/linux_offline_execution.py](../tools/linux_offline_execution.py)):

| Boundary | PC | Executed blocks since U-Boot release | Evidence at the boundary |
|---|---|---:|---|
| B0 Linux entry | 0x8000 | 799,221 | handoff state above |
| B1 decompressor relocated | 0x265c1c | 894,312 | **exactly** the predicted `dest + (restart − (restart & ~31))`; TTBR0 0x4000, decompressor MMU and caches on |
| B2 decompression complete | 0x266460 | 7,873,135 | [0x8000, +Image) **byte-identical** to `arch/arm/boot/Image` |
| B3 kernel entry | 0x8000 | 7,873,136 | r0 = 0, r1 = 0, r2 = 0x3800000; SCTLR.M = SCTLR.C = 0 |
| B4 first virtual instruction (`__mmap_switched`) | 0xc01ce2d0 | 7,875,042 | SCTLR 0x10c53c7d (MMU on), TTBR0 0x4059, section 0xc00 mapped |
| `start_kernel` → `setup_arch` → `paging_init` → `unflatten_device_tree` → `mm_core_init` → `sched_init` → `init_IRQ` | 0xc01d1538 | 8,936,963 | printk log decoded from memory |

At every boundary the DTB, initrd, framebuffer and kinfo bytes are unchanged; a write observer on their physical and linear-map addresses saw no store after B0; MMIO, I2C and GPIO activity after B0 is zero. The decoded kernel log shows `Machine model: Anbernic RG35XX (original, Actions ATM7039S) - experimental`, the kinfo (map) and framebuffer (nomap) reservations, the 256 MiB zone, the final command line and `NR_IRQS: 16`.

**Finding: four-CPU description with `CONFIG_SMP=n`.** `arm_dt_init_cpu_maps` warns once with a call trace: `WARNING … devtree.c:131 … DT /cpu 2 nodes greater than max cores 1, capping them` (linux-exec and generic). It is non-fatal (the kernel continues). It is the direct consequence of the Part 1 decision to describe all four physical CPUs, which this assignment keeps. The call trace will appear in the on-screen log of a physical run and must not be mistaken for a failure. Describing only CPU0 would remove it; that is a Part 3 decision.

What is genuine and what is not: every instruction from 0x8000 to `init_IRQ` was executed by the emulated ARM core from the firmware-produced state, with no skipped, replaced or forced code. Not modelled: caches, TLB and branch-predictor maintenance (Unicorn executes them as no-ops, so cache-coherency faults cannot appear here); the CPU identity is Unicorn's Cortex-A15 r2p1 (MIDR `0x412fc0f1`) used by the PR #10 runtime, so `__lookup_processor_type` selected a different `proc_info` entry than a Cortex-A9 would (in a UP kernel both paths skip the ACTLR/SMP writes; the difference is not verified). The guard's write hook covers only [0, 2³¹); kernel virtual stores are checked by the observer and by region hashes.

**Execution boundary and blocker.** The run stops at `init_IRQ` by plan. Continuing needs (1) GIC distributor/CPU-interface behaviour at 0xb0021000/0xb0020100 and (2) Owl T0/T1 behaviour at 0xb0168000, as Linux drivers use them: the PR #10 device models were built to answer the original firmware, so continuing would either use models never validated for these access patterns or require new speculative SoC emulation. That is disproportionate for Part 2. Implication for physical testing: everything up to the first GIC access has been executed from the real firmware handoff; GIC init, timer delivery (CP6/CP7) and everything later is evidenced only generically (§10) and must be observed physically.

## 10. Generic ARM emulation (generic; not ATM7039S validation)

QEMU 8.2.2 `vexpress-a9`, MIDR set to the physical `0x414fc091`, device tree [linux/emulation/qemu-vexpress-a9.dts](../linux/emulation/qemu-vexpress-a9.dts) (QEMU addresses, four CPU nodes as on the target, ARM global timer in place of the Owl timer at QEMU's 100 MHz, framebuffer in RAM). The *unchanged* zImage and initramfs ([part2-generic-emulation.json](../evidence/linux/part2-generic-emulation.json)) register simplefb/fbcon, run `/init` at 0.25 s, record the CP9 entry at 0.30 s in the kernel log, show the report and two heartbeats with advancing uptime and timer interrupts on the screen (recovered by exact matching against the kernel's 8×16 font), and draw the CP9 tile and word exactly. No panic, oops or BUG; one WARNING (the CPU-count warning above). This exercises the generic ARMv7, GIC, simplefb, fbcon, initramfs and userspace paths of the real binaries; it says nothing about the Owl timer, the ATM7039S GIC instance, the inherited display path or the original handoff.

## 11. Remaining hardware uncertainties

* Absolute timer frequency (24 MHz nominal) and Owl timer interrupt delivery on SPI 11 through the real GIC (CP6/CP7).
* Whether the scanout honours the alpha byte (`a8r8g8b8` inference), and whether simplefb/fbcon output appears as expected on the inherited display path.
* Cortex-A9 r4p1 behaviour of the processor setup path and cache maintenance (not modelled offline).
* Residual DMA from unsampled masters; the Part 1 discrepancies and model corrections (unchanged).

## 12. Recovery-stage compatibility (Part 3 preparation; nothing selected)

*exec* facts that constrain any design: the original U-Boot loads exactly three files (`uImage` → 0x7fc0, `ramdisk.img` → 0x1ffffc0, `kernel.dtb` → 0x3800000) and runs `bootm 0x7fc0 0x1ffffc0 0x03800000`; it also tries `boot.scr` ("Unable to read file boot.scr"), an unverified and unused capability; a legacy image with load ≠ 0x8000 is copied and entered at its load address.

| Candidate | How U-Boot loads it | Linux stays an independent artifact? | Notes |
|---|---|---|---|
| A. Composite kernel uImage: `[stage][pad][unchanged zImage]` at 0x8000 | as today (one uImage) | yes: the zImage bytes are appended unchanged and hash-checkable | the zImage is position independent (AUTO_ZRELADDR: PC & 0xf8000000 + 0x8000), so the stage can branch to it in place; its decompressor then relocates above the inflated kernel as today. The stage region becomes kernel memory after the jump (stage not resident). In-place zImage and stack move up by the stage size; the margins (§7) are 28+ MiB |
| B. Stage as uImage, zImage inside a combined RAM disk | stage copies the zImage out, initramfs follows it | yes, but the RAM-disk format becomes project-specific | U-Boot publishes initrd bounds for the whole blob; the stage would have to rewrite `/chosen` initrd properties: more firmware-state manipulation |
| C. Direct baseline (today's set) | unchanged | yes | must be kept for comparison so that recovery-stage effects can be isolated |

Requirements for any stage (derived from §8–9): hand over exactly the measured entry state (r0 = 0, r1 = 0, r2 = 0x3800000, SVC, IRQ/FIQ masked, ARM state, MMU and D-cache off; if the stage enables caches it must clean and invalidate them and disable them before the jump); leave the DTB (≤ 0x3789 bytes after fixups), the initrd and the kinfo region untouched, and use stack and scratch memory only below 0x02000000 outside the zImage it is about to run (the PR #11 diag-2 payload, 68 KiB, ran with caches off); leave Owl T1 disabled with no pending interrupt (timer-owl resets T0/T1, but a pending SPI 11 at GIC init must not be assumed harmless); keep the GIC distributor state it found (Linux reinitialises it); do not change DE, CMU, pinmux or PMIC registers on the Linux path (the confirmation input must be read with passive reads only); and never run concurrently with Linux. Recovery memory needs are small compared with the margins; the stage's own region is temporary and Linux-owned after the jump.

## 13. Combined diagnostics compatibility (Part 3 preparation; nothing activated)

* **Reservation.** Reusing kinfo is not recommended: it holds the inherited vendor record that the diagnostics are meant to read, and it is mapped (`reserve`, not `no-map`). The Part 1 candidate `diag-marker` [0x0fd2c000, 0x0fd3c000) lies in the unused tail of the vendor framebuffer carve-out (U-Boot writes only the first 0x12c000 bytes; no U-Boot runtime, decompressor, early page table or kernel image region reaches it). With the real artifacts it has no overlap in any phase (`linux_memory_layout.py --with-diagnostic-region`); the only failing check is that no `no-map` node covers it, which is correct because it is **not** in the baseline DTS. A `no-map` node would keep it out of the linear map and the page allocator, keep the kernel's caches away from it, and (with `STRICT_DEVMEM`) leave it readable through `/dev/mem` because no-map memory is not registered as System RAM (*upstream*, to be verified).
* **Coherency.** A stage running with caches off writes DRAM directly; Linux userspace reads through an uncached `/dev/mem` mapping. A stage that enables caches must clean the record before the jump.
* **Record requirements:** magic and schema version; total length; producing build identity (bare-metal `d2-…` style and Linux `l2-…`); measurement inventory identity (as `inventory_tag` in diag-2); CRC-32 or SHA-256 over the record; provenance (which stage wrote each section); stage and completion state; counter semantics (T0 ticks at a nominal 24 MHz, 32-bit with the documented wrap rule of `tools/timer_wrap.py`; Linux uses CLOCK_MONOTONIC); separate immutable pre-Linux section and Linux-written checkpoint section. Hardware reads must be classified passive versus side-effecting (FIFO pops, W1C status, interrupt acknowledge), and pre-Linux-safe reads are not automatically safe once a Linux driver owns a block.
* **Persistence:** only the same-boot transfer is needed; nothing depends on DRAM retention across a reset, and no SD, PMIC scratch or other persistent mechanism was added.

## 14. Physical-execution blockers (unchanged by Part 2)

* **PB-1 is not resolved.** The 8 s PMIC long-press is a reset (SYS_CTL2 0x2680), not a power-off; after a reset the original U-Boot boots the same experiment again; the PR #11 PMIC shutdown is physically demonstrated but is not part of this image; a dark screen cannot be told apart from a hang or a power-off without further evidence; powered card removal and battery depletion are not approved recovery methods. No persistent power-button setting, watchdog or PMIC write was introduced.
* The images carry `NOT APPROVED FOR PHYSICAL EXECUTION` in the build output (`boot/NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt`), in `/init`, in the manifest and in the CI artifact name.

## 15. Recommendations for Part 3

1. Implement the bare-metal recovery stage on candidate A (composite uImage), keeping the direct image set as the baseline; prove its handoff with the same firmware-backed suite (`--continue-into-linux` must still reach `init_IRQ` with identical region hashes).
2. Decide the CPU description (four CPUs and a known warning, or CPU0 only).
3. Add the `no-map` diagnostic reservation only with its record format and a test that reads it back in the generic emulation.
4. Extend `/init` to the CP10 diagnostic and optical export, reusing diag-2 host decoding.
5. Physical milestones to plan for: CP6/CP7 (GIC and Owl timer), CP8 (simplefb on the inherited scanout), the timer rate.

## 16. Verification

| Command | Result |
|---|---|
| `python tools/linux_build.py build --clean` (twice, independent sources) + `compare` | PASS; 14/14 outputs identical; build `l2-2fcc3f8ea0bac` |
| `python tools/linux_build.py verify` | PASS |
| `python tools/linux_uboot_acceptance.py … suite … --continue-into-linux --deep` | 7/7 branches as expected; real set ACCEPTED (25/25), Linux execution 9/9 checks, deepest boundary `init_IRQ` |
| `python tools/linux_uboot_acceptance.py … baseline` / Part 1 `candidate` | final DTBs `978a127d…` / `601a5abd…` (Part 1 reproduced) |
| `python tools/linux_generic_emulation.py run` | PASS 10/10 (generic ARM only) |
| `python -m unittest tests.test_linux_part2` | 33 tests OK with `ATM7039S_LINUX_BUILD` |
| Repository validation and CI | see the PR description |
