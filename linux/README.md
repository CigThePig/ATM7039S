# Modern Linux on the original RG35XX

## Current development baseline

[OBS-016–019](../baremetal/physical/2026-12-12-openoyster/README.md) (2026-12-12): L0-SYSTEM and L0-USB passed executed checks, including RTC readback, corrected display timing and read-only filesystem access. L0-SMP brought all four cores online with correct coherency and computation; grouped timer/IPI check PARTIAL, individual PASS, missing TWD clock error remains. L0-MEDIA failed at the visible handoff and is excluded from new operator packages. Final restored Koriki boot reported. The older table below retains historical trial outcomes.

The original ATM7039S RG35XX booted Linux 6.12 with CPU0, userspace, inherited 640×480 framebuffer and timer IRQ progression in [OBS-007](../baremetal/physical/2026-12-03-linux-L0/README.md). The latest integrated trial confirmed all 17 controller inputs using the Koriki selection rule and a correct single-sector TF1 read without SCR. Reads after SCR returned corrupted data in [OBS-012](../baremetal/physical/2026-12-07-linux-L0-bench/README.md). The corrected native Linux path subsequently passed single-sector, multiblock and repeat reads after SCR in [OBS-013](../baremetal/physical/2026-12-09-openoyster-suite/README.md).

| Profile | Use now | Remaining evidence |
| --- | --- | --- |
| L0-NATIVE, L0-PERIPH, L0-SMP | One suite with three isolated profiles for read-only TF1, native peripherals and four-core startup. Audio, USB and PMIC interrupts are disabled in the peripheral profile. [Package](part3/native/README.md) · [Owner guide](../baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md) | [OBS-013–015](../baremetal/physical/2026-12-09-openoyster-suite/README.md): native 10/10 PASS; peripherals mixed, manual scanout PASS; SMP CPU0 only. All cards restored; Koriki boots. |
| L0-BENCH | Interactive OpenOyster UI, Koriki controller selection and read-only TF1 diagnostics. [Package](part3/bench/README.md) · [Owner guide](../baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md) | The current build exercises consecutive CMD17 reads and a two-block CMD18 with explicit stop. Both await physical confirmation. |
| L0 | Completed Part 7 diagnostic trial with two owner-observed automatic shutdowns. [Owner guide](../baremetal/recovery/L0-PART7-PHYSICAL-TEST-GUIDE.md) · [Verification](../reports/l0-shutdown-diagnostic-verification.md) | OBS-007 stopped before EN_S1 after a SYS_CTL3 failure. The owner recovered and restored Koriki. Part 7 produced no failure trace, so the cause and shutdown reliability remain open. |
| L0-DEV | Minimal CPU0 Linux for functional experiments; initial completion/exit trial completed. [Owner guide](../baremetal/recovery/L0-DEV-PHYSICAL-TEST-GUIDE.md) | Completion photographed; successful exit owner-reported, restoration verified. Preserve as the no-PMIC fallback. |
| L1 | Available when a concrete regression stops before the framebuffer console. CP4–CP7 markers separate early kernel, GIC setup and timer delivery. | Existing isolated, firmware-backed and generic evidence is retained. Review the exact L1 variant against the failure and recovery needed. A no-termination instrumented derivative could be reviewed if useful. |
| L2 | Optional diagnostic infrastructure. Reuse record and optical export code for specific questions. | Bulk physical capture is deferred. Firmware-backed L2 hits an unmodeled S0 read. Isolated and generic controls cover their declared models. |
| SMP development | Separate kernel and DT with four Cortex-A9 cores and the Koriki-derived startup sequence. [SMP build](patches/README.md) · [Related Owl comparison](../reports/linux-compatibility.md#related-owl-ports) | Cross-built and tested with synthetic MMIO. OBS-015 reached CPU0 only; OBS-017 supersedes that startup result with four cores and coherency PASS. Timer/clock issue remains. |

L0-DEV uses the L0 recovery stage, descriptor and legacy image name, unchanged Part 2 Linux zImage, CPU0-only DT, inherited reservations and boot arguments. Its distinct `ramdisk.img` carries the new init. The recovery screen therefore identifies L0; the Linux screen identifies L0-DEV and its exact init and kernel. Build with `python tools/part3_build.py build`; `--skip-l1-kernel` omits L1/L2 when working on L0 or L0-DEV. Inputs and profile differences are in the [profile specification](../specifications/part3-profiles.json).

The development /init compiles without the direct-MMIO backend, PMIC routines, simulators and export objects. Its normal Linux path prints CP9 and three heartbeat samples, records a bounded completion summary in the RAM-resident kernel log and sleeps using the existing Linux mechanism. It adds no PMIC, block-storage, suspend, USB, voltage, clock or reset operation to Linux. The owner initiates a separate hardware POWER reset. The reviewed recovery stage then runs its normal default shutdown. RQ2 restart from INERT HALT and OBS-007 restart from the observed Linux failure support trying this route. Neither establishes recovery from every hang or reliability of the intermittent recovery-stage shutdown.

### L0-DEV offline verification

The [build at 671e183](https://github.com/CigThePig/ATM7039S/actions/runs/47464073501) completed all eight jobs. Two clean Part 3 build directories matched 51 files, including all four L0-DEV boot files and its ARM executable. The [downloaded ZIP](https://github.com/CigThePig/ATM7039S/actions/runs/47464073501/artifacts/15910114065) passed the trusted installer request, archive CRC and source-input checks. Extracted boot bytes identify package `p3-6593357587330`, init `i3-fba726f4cdabe`, kernel `l2-2fcc3f8ea0bac` and recovery `r3-96e78a2cbcf8a`. The recovery stage, `uImage`, DTB and boot arguments match the reviewed Part 7 reference, whose same components were physically used in OBS-007. The L0-DEV ramdisk is 12,779 bytes; the embedded ARM ELF has no direct-register, I²C or PMIC backend symbols or `/dev/mem` path. Its measured memory layout passed.

Generic vexpress-a9 emulation reached the idle completion screen with three advancing IRQ samples, framebuffer mmap and timer PASS records in the RAM kernel log, and no CP11. The simulated diagnostic L0 success and SYS_CTL3 fault controls passed separately. The previous Part 7 firmware-backed results apply to the original archive and support the preserved handoff. L0-DEV's distinct ramdisk has no fresh ATM7039S firmware-backed result, but its completion was physically photographed on Dec 5, with successful exit reported by the owner and restoration independently verified. See [OBS-008/009](../baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md) for evidence limits.

## Physical update: 2026-12-05

[OBS-008/009](../baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md) records both trials, exact installed/restored hashes and screen transcriptions. Part 7 succeeded twice; the observer may affect timing, but no root cause or reliability claim follows. L0-DEV completed with PMIC shutdown disabled. Further work should deliver tangible functionality; a short smoke test is sufficient for a minor change unless its risk or an actionable question warrants more. Historical records and exact profiles remain unchanged.

## L0-INPUT opt-in D-pad trial

The [L0-INPUT profile](part3/input/README.md) uses the inherited framebuffer console for a bounded four-direction diagnostic and the L0-DEV POWER exit convention. See the [owner trial and artifact status](../baremetal/recovery/L0-INPUT-PHYSICAL-TEST-GUIDE.md). The [D-pad demonstration](../research/adb/computational/dpad.md) records where the mapping came from and why the initial userspace wait failed.

## L0-BENCH: several questions per boot

The [L0-BENCH package](part3/bench/README.md) adds all 22 Koriki controller pads and a read-only SD2 bench driver to L0-GAMEPAD. Its menu runs the wiring survey, the Koriki selection rule and the [pre-registered SD read variants](../research/adb/computational/evidence/tf1-datapath.json). An SD failure disables the SD driver until restart. The controller pages remain available. [Owner guide](../baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md)

## Physical update: 2026-12-06 and 2026-12-07

[OBS-010/011](../baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md): L0-GAMEPAD worked for 12/17 controls with the interactive UI PASS; the five failures were the A-group pads. TF1 completed discovery, SCR, IRQ and DMA but failed the CMD17 sector hash. [OBS-012](../baremetal/physical/2026-12-07-linux-L0-bench/README.md): L0-BENCH confirmed the C-group alternates and the Koriki `drop-A` rule (17/17). A CMD17 without a preceding SCR returned the correct sector; reads after SCR were corrupted with digests no preregistered model predicted. Carry the 17-control implementation and the bench forward. The subsequent native suite qualified sampled consecutive and multi-sector reads after SCR (OBS-013); filesystem reads were subsequently qualified in OBS-016; writes remain unqualified.

## Experiment record

Keep the question, decision it informs, exact change and artifact, expected observations, minimum useful evidence, tolerable failures, recovery steps, material stop conditions, and criteria for repeating or deferring the work. One short test card is sufficient for a routine smoke test. Preserve original recordings, raw decoded bytes, automatic install and restore logs, and a brief record of any deviations. Identify provenance as physical, firmware-backed emulation, generic emulation, or synthetic.

Use PASS, FAIL, PARTIAL, INCONCLUSIVE, NOT TESTED or NOT APPLICABLE for each relevant outcome. OBS-007 as interpreted today:

| Outcome | OBS-007 |
| --- | --- |
| Functional | Linux boot and /init **PASS**. Inherited framebuffer **PASS**. Timer progression **PASS**. Linux automatic shutdown **FAIL** at SYS_CTL3. |
| Diagnostic | **PARTIAL**. The observed screen identified the failed write/verification stage. It did not establish the transfer-level cause. |
| Recovery | **PASS** from this observed Linux failure. POWER reset returned to recovery and default shutdown. Verified restoration and normal Koriki boot/shutdown **PASS**. |
| Safety and containment | **PASS** for the observed prerequisite failure. EN_S1 was skipped and no blind retry occurred. Keep the separate startup anomaly in the original record. |

An unresolved problem blocks operations that depend on it, claims that require its evidence, or experiments where it materially changes safe access, recoverability, memory integrity, storage or electrical behavior. Unrelated work can proceed with reviewed access and appropriate recovery. Choose verification based on the consequences. Tier 1 routine work uses targeted tests and integration checks. Tier 2 hardware-facing work adds source and prerequisite review, targeted compilation/emulation and a controlled owner trial. Tier 3 work (PMIC sequencing, voltage, clocks, DRAM, persistent writes or recovery changes) adds detailed review, relevant negative controls, exact artifact checks and explicit owner authorization. A single exploratory diagnosis can inform an implementation. A reliability claim requires repeated trials under defined conditions.

## Targeted diagnostics

| L2 capability | Disposition |
| --- | --- |
| Bounded boot log, CP9, timer/uptime progression and inherited fb reporting | Immediately useful with existing L0 or L0-DEV outputs. Keep the fixed metadata and provider-specific read boundaries. |
| Checkpoint slots, same-boot A7DR record and existing A7DX/QR framing | Reuse when a specific pre-console or cross-stage question needs it. Select the needed fields, preserve CRC/current-length checks and verify reserved-memory ownership before enabling the record on another profile. |
| Repeating legacy identity, memory, platform enumeration and register snapshots without a specific question | Existing OBS-003, OBS-007 and PR #13 evidence cover the established comparators. Prioritize evidence that changes an implementation decision. |
| 605 S0, 138 S1, 110 Linux passive-read rows | Defer the bulk run. Review exact executing drivers, ownership, gates, read-to-clear/consume semantics and timing for any proposed subset. Owner authorization and applicable recovery are required for that subset. |
| Full optical/cross-stage reconciliation as a standard milestone | Optional research. The L2 infrastructure and original evidence stay available. |

PR #13 pinned Koriki Linux 3.10.37 #75 and historical ATC2603C binding at I²C1 `0xb0174000`, adapter 1, address `0x65`. Its normal IRQ/regmap path and late direct PMIC path are distinct from the L0 polled initramfs transport. The mapped GIC/timer behavior established by OBS-007 covers the observed timer IRQ path. A driver name or clocksource selection alone establishes registration/selection. PR #13 reconciled the 87,096 KiB legacy boot-accounting delta, with 24,596 KiB outside final legacy MemTotal and exact per-page attribution still open. Keep the modern reservations in their own phase. [Pinned characterization](https://github.com/CigThePig/ATM7039S/blob/c715ac6e915025cd25fc33982a104ca6c5bf4719/adb_research/koriki-75-characterization.md) · [Pinned ADB findings](https://github.com/CigThePig/ATM7039S/blob/c715ac6e915025cd25fc33982a104ca6c5bf4719/adb_research/measurement-qualification-findings.md).

A legacy driver can run live getters from power-supply `uevent`, wait on charger state, consult a CPU frequency provider, update runtime PM accounting during a duration read or consume FIFO contents. A bounded nonclearing log snapshot is a distinct operation from consuming or following a ring. Attribute the exact implementation before admitting each measurement. Default to reviewed boot logs and fixed metadata for registration, then test actual peripheral function through a separately reviewed path. Legacy callback results do not establish modern driver behavior. [Pinned safety register](https://github.com/CigThePig/ATM7039S/blob/c715ac6e915025cd25fc33982a104ca6c5bf4719/adb_research/safety-register.md) · [Part 7 exact access inventory](../reports/l0-shutdown-diagnostic-verification.md#exact-l0-userspace-operations).

## Roadmap toward OpenOyster

1. Dedicated L0 trials are complete ([OBS-008/009](../baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md)). Proposed next integration: persistent interactive userspace with deliberately triggered Part 7 instrumented shutdown, preserving L0-DEV as the no-PMIC fallback. Collect incidental shutdown evidence during ordinary development; retain fail-closed checks and failure export, review I²C ownership before native driver integration, and validate the new trigger proportionately. This combined baseline is not implemented or authorized by the present record. Plan reliable Linux sys-off for release, with battery/external-power behavior identified. No dedicated repetitions without an actionable question or regression.
2. Carry the [observed 17-control mapping and Koriki selection rule](../baremetal/physical/2026-12-07-linux-L0-bench/README.md) into the interactive development baseline. Keep raw input diagnostics available and leave the PMIC POWER key with recovery.
3. Qualify native TF1 reads after SCR through the standard MMC/block stack with [L0-NATIVE](part3/native/README.md); L0-BENCH remains the register-level fallback. Preserve the post-SCR comparison until the failure is understood or a reliable read path bypasses it. Use the verified transfer contract to move toward the standard MMC/block stack. Verify persistent writes separately.
4. Qualify the [SMP build](patches/README.md) with L0-SMP, independently of storage so that first-time coherency and DMA changes can be attributed. Bring up native panel and scanout with bounded mappings. Compare performance with CPU0 on a reproducible workload before changing CPU frequency or voltage.
5. Add audio once clock, DMA and codec paths are understood. Add battery reporting and USB with exact provider, role and supply behavior reviewed. Defer graphics acceleration and tighter memory reservations until workloads or ownership evidence justify them. Treat independent boot and replacement of any firmware stage as a separate change to the recovery and initialization contract.

Maintain the verified spare-card path, original backups and exact artifact identities. Unreviewed access to clocks, regulators, DRAM timing and persistent firmware stays outside these experiments. A dark display alone does not establish an off state; never remove the card while powered or uncertain.

## Original kernel build reference

Part 2 produced the reproducible [reference image set](../reports/linux-kernel-construction.md). This section documents that offline package. Later L0 boots used a recovery stage and are recorded in the [physical observation index](../evidence/observations/README.md). Target: the original Anbernic RG35XX (Actions ATM7039S), not the H700 models. Rationale and evidence: [reports/linux-implementation-foundation.md](../reports/linux-implementation-foundation.md).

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
