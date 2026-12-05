# First modern Linux experiment (PR #12 parts 1, 2 and 3)

> **Part 3:** the recovery stage, the experimental profiles R/L0/L1/L2, the boot-checkpoint patch, the part 3 `/init` and the unified diagnostics are described in [reports/pr12-recovery-and-instrumented-linux.md](../reports/pr12-recovery-and-instrumented-linux.md); build them with `python tools/part3_build.py build` (inputs: [part3/](part3/), [initramfs/part3/](initramfs/part3/), [patches/](patches/)). The Part 2 files below are unchanged and remain the reference (profile B). Nothing is approved for physical execution.

**Status: Part 2 builds a real, reproducible image set from these inputs ([report](../reports/pr12-linux-kernel-construction.md)). It is NOT APPROVED FOR PHYSICAL EXECUTION (PB-1) and has not run on hardware (Part 4).** Target: the original Anbernic RG35XX (Actions ATM7039S), not the H700 models. Rationale and evidence: [reports/pr12-linux-implementation-foundation.md](../reports/pr12-linux-implementation-foundation.md).

## What is here

| File | Purpose | Checked by |
|---|---|---|
| [dts/atm7039s.dtsi](dts/atm7039s.dtsi), [dts/atm7039s-rg35xx.dts](dts/atm7039s-rg35xx.dts) | Minimal device tree: memory, 4 Cortex-A9 CPUs (no enable-method), GIC, Actions timer on a fixed 24 MHz clock, no-map framebuffer and kinfo reservations, `/chosen` simple-framebuffer | `python tools/linux_dt_check.py` |
| [config/atm7039s-bringup.config](config/atm7039s-bringup.config) | Kconfig fragment applied on top of `allnoconfig` | `python tools/linux_kconfig_check.py resolve --linux-src DIR` |
| [config/kconfig-policy.json](config/kconfig-policy.json) | Required, forbidden and reviewed auto-enabled symbols, each with a reason | same |
| [boot/uEnv.txt](boot/uEnv.txt) | The only boot-file customization: kernel arguments for the original U-Boot | `tools/linux_uboot_acceptance.py candidate` |
| [build-lock.json](build-lock.json) | Part 2: pinned Linux commit and tree, toolchain identity, reproducibility environment, `/init` flags | `tools/linux_build.py` |
| [initramfs/init.c](initramfs/init.c), [initramfs/contents.json](initramfs/contents.json) | Part 2: the static nolibc `/init` (CP9 report, marker, heartbeat; no power-down) and the complete archive definition | `tools/initramfs.py check` |
| [emulation/qemu-vexpress-a9.dts](emulation/qemu-vexpress-a9.dts) | Part 2: **generic ARM emulation only** (QEMU addresses, global timer); never an ATM7039S description | `tools/linux_generic_emulation.py` |
| [patches/](patches/) | Part 2: none; the first image set is unmodified upstream | build lock `patches.applied` |

## Building the image set (Part 2)

```sh
python tools/linux_build.py build --clean      # -> build/linux/boot/{uImage,ramdisk.img,kernel.dtb,uEnv.txt} + manifest.json
python tools/linux_build.py verify
python tools/linux_build.py check-reference    # bit-for-bit comparison with evidence/linux/part2-build-manifest.json
```

Needs Ubuntu 24.04 packages `clang-18 lld-18 llvm-18 flex bison make bc device-tree-compiler` (plus `qemu-system-arm` for the generic emulation) and Python with `pyelftools`. The Linux source is fetched by exact object into `build/cache/linux-src` (or `--src`/`ATM7039S_LINUX_SRC`). CI (`linux-build` job) uploads the image set as the artifact `atm7039s-linux-image-set-NOT-FOR-PHYSICAL-EXECUTION` (90 days); after it expires, the command above reproduces the same bytes.

Specifications: [contract](../specifications/linux-bringup-contract.json), [memory layout](../specifications/linux-memory-layout.json), [hardware-access policy](../specifications/linux-hardware-access-policy.json), [checkpoints and termination](../specifications/linux-boot-checkpoints.json), [readiness](../specifications/linux-bringup-readiness.json).

## Source and toolchain

* Linux `adc218676eef25575469234709c2d87185ca223a` (v6.12) from `https://github.com/torvalds/linux`. Fetch the exact object: `git init linux && cd linux && git fetch --depth 1 https://github.com/torvalds/linux adc218676eef25575469234709c2d87185ca223a && git checkout FETCH_HEAD`.
* LLVM/Clang 18 with ld.lld (`ARCH=arm LLVM=1`), the toolchain that reproduced the PR #11 payloads bit for bit. dtc 1.7.0. Kconfig resolution also needs `make`, `flex` and `bison`.

## Configuration in one paragraph

ARMv7-A multiplatform with `ARCH_ACTIONS` (the only non-test way to build the upstream Owl timer driver), **uniprocessor**, VFP/NEON, device-tree boot with `AUTO_ZRELADDR`, gzip zImage, initramfs-only root (no block layer, no MMC, no networking, no modules), `simplefb` + `fbcon` on `tty0`, `/dev/fb0` (`FB_DEVICE`, added in Part 2), `/dev/mem` for the Part 3 diagnostic. Every clock, reset, pinctrl, power-domain, I2C/PMIC, regulator, DMA, UART, watchdog, thermal and DRM driver is off. `ARCH_ACTIONS` also builds the ARM global timer and L2X0 code; neither runs: the DT has no node for them and the generic DT machine never calls `l2x0_of_init`.

## Device tree decisions

* **Four CPUs, no enable-method, `CONFIG_SMP` off**: describes the real topology (SCU reports four cores) without any secondary-CPU start path. Part 2 execution shows the kernel prints a non-fatal `WARNING … devtree.c:131 "DT /cpu 2 nodes greater than max cores 1, capping them"` with a call trace for this; it is expected.
* **No clock controller**: the timer uses a `fixed-clock` (24 MHz, *nominal*), so no driver can change a PLL, gate or reset. `clk_ignore_unused` stays on the command line but has nothing to act on.
* **No PL310, SCU, TWD, global timer, PMU node**: the L2 cache stays disabled as inherited.
* **Framebuffer**: `reg = <0x0fc00000 0x12c000>`, 640×480, stride 2560, `a8r8g8b8`, `memory-region` to a `no-map` reservation (ARM `ioremap_wc` refuses linear-mapped RAM). No clocks/regulators: Linux must not manage what it did not set up.
* **Node named `/memory`** (dtc warns about the missing unit address): the original U-Boot looks up exactly that path; `/memory@0` would get a duplicate.
* `actions,atm7039s` and `actions,atm7039s-timer` are **proposed, experimental** compatibles. The timer also lists `actions,s500-timer` because the register layout and programming are identical in the ATM7039S vendor sources; no other S500 equivalence is claimed.

## Command line

U-Boot always rebuilds `/chosen/bootargs` as `console=ttyS3 <uEnv bootargs> androidboot.dvfslevel=0x705x [allenS500=1] androidboot.bootdev=sd boot_dev=sd2`. The uEnv value `console=tty0 clk_ignore_unused rdinit=/init loglevel=8 panic=0` makes `tty0` the last (and only real) console, shows every message, and never reboots on panic. The vendor tokens are harmless (see the contract).

## Validation commands

```sh
python tools/linux_dt_check.py                                   # compile + policy checks
python tools/linux_kconfig_check.py resolve --linux-src ../linux  # Kconfig resolution + policy
python tools/linux_memory_layout.py validate --dtb out.dtb        # planning estimates until Part 2
python tools/linux_memory_layout.py validate --zimage zImage --initrd ramdisk.img --dtb out.dtb \
    --decompressor-elf <build>/kernel/arch/arm/boot/compressed/vmlinux                         # Part 2 (exact)
python tools/linux_uboot_acceptance.py --firmware-dir DIR candidate --image uImage --dtb out.dtb --uenv linux/boot/uEnv.txt
```

The last command needs the pinned Koriki v1.0 image (`tools/acquire_firmware.py`) and takes about 2 minutes; it executes the original U-Boot under the PR #10 models and stops at the kernel entry. Part 2 adds `--ramdisk`, the negative-control `suite` mode and `--continue-into-linux [--deep]` (continue the same execution into the real zImage up to `init_IRQ`). **Acceptance is not a Linux boot.**
