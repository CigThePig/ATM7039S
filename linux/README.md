# First modern Linux experiment: development foundation (PR #12 part 1)

**Status: specification and validated inputs only. No kernel has been built (Part 2) or run on hardware (Part 4).** Target: the original Anbernic RG35XX (Actions ATM7039S), not the H700 models. Rationale and evidence: [reports/pr12-linux-implementation-foundation.md](../reports/pr12-linux-implementation-foundation.md).

## What is here

| File | Purpose | Checked by |
|---|---|---|
| [dts/atm7039s.dtsi](dts/atm7039s.dtsi), [dts/atm7039s-rg35xx.dts](dts/atm7039s-rg35xx.dts) | Minimal device tree: memory, 4 Cortex-A9 CPUs (no enable-method), GIC, Actions timer on a fixed 24 MHz clock, no-map framebuffer and kinfo reservations, `/chosen` simple-framebuffer | `python tools/linux_dt_check.py` |
| [config/atm7039s-bringup.config](config/atm7039s-bringup.config) | Kconfig fragment applied on top of `allnoconfig` | `python tools/linux_kconfig_check.py resolve --linux-src DIR` |
| [config/kconfig-policy.json](config/kconfig-policy.json) | Required, forbidden and reviewed auto-enabled symbols, each with a reason | same |
| [boot/uEnv.txt](boot/uEnv.txt) | The only boot-file customization: kernel arguments for the original U-Boot | `tools/linux_uboot_acceptance.py candidate` |

Specifications: [contract](../specifications/linux-bringup-contract.json), [memory layout](../specifications/linux-memory-layout.json), [hardware-access policy](../specifications/linux-hardware-access-policy.json), [checkpoints and termination](../specifications/linux-boot-checkpoints.json), [readiness](../specifications/linux-bringup-readiness.json).

## Source and toolchain

* Linux `adc218676eef25575469234709c2d87185ca223a` (v6.12) from `https://github.com/torvalds/linux`. Fetch the exact object: `git init linux && cd linux && git fetch --depth 1 https://github.com/torvalds/linux adc218676eef25575469234709c2d87185ca223a && git checkout FETCH_HEAD`.
* LLVM/Clang 18 with ld.lld (`ARCH=arm LLVM=1`), the toolchain that reproduced the PR #11 payloads bit for bit. dtc 1.7.0. Kconfig resolution also needs `make`, `flex` and `bison`.

## Configuration in one paragraph

ARMv7-A multiplatform with `ARCH_ACTIONS` (the only non-test way to build the upstream Owl timer driver), **uniprocessor**, VFP/NEON, device-tree boot with `AUTO_ZRELADDR`, gzip zImage, initramfs-only root (no block layer, no MMC, no networking, no modules), `simplefb` + `fbcon` on `tty0`, `/dev/mem` for the Part 3 diagnostic. Every clock, reset, pinctrl, power-domain, I2C/PMIC, regulator, DMA, UART, watchdog, thermal and DRM driver is off. `ARCH_ACTIONS` also builds the ARM global timer and L2X0 code; neither runs: the DT has no node for them and the generic DT machine never calls `l2x0_of_init`.

## Device tree decisions

* **Four CPUs, no enable-method, `CONFIG_SMP` off**: describes the real topology (SCU reports four cores) without any secondary-CPU start path.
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
python tools/linux_memory_layout.py validate --zimage zImage --initrd ramdisk.img --dtb out.dtb   # Part 2
python tools/linux_uboot_acceptance.py --firmware-dir DIR candidate --image uImage --dtb out.dtb --uenv linux/boot/uEnv.txt
```

The last command needs the pinned Koriki v1.0 image (`tools/acquire_firmware.py`) and takes about 4 minutes; it executes the original U-Boot under the PR #10 models and stops at the kernel entry. **Acceptance is not a Linux boot.**
