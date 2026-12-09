# Bare-metal recovery and instrumented Linux boot

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

> Historical Part 3 design and offline evidence. The [current Linux baseline](../linux/README.md) supersedes the original sequential physical progression in this report.

**Part 4 update.** [OBS-006](../baremetal/physical/2026-12-02-recovery-RQ2/README.md) satisfies PB-1 for recovery from INERT HALT. Linux recovery is physically untested. See the [L0 execution-readiness review](l0-first-boot-readiness.md).

**Status at Part 3 closeout: Part 3 complete offline. No physical experiment was run or is authorised. PB-1 remains UNRESOLVED until the recovery stage is physically qualified (Part 4 experiment A). Every image is NOT APPROVED FOR PHYSICAL EXECUTION;** `baremetal/recovery/approvals.json` is empty. Part 2: [linux-kernel-construction.md](linux-kernel-construction.md). Operator guide and Part 4 procedure: [baremetal/recovery/README.md](../baremetal/recovery/README.md).

Evidence classes (AGENTS.md): *phys* (physical capture OBS-003), *exec* (original Koriki v1.0 firmware instructions under the PR #10 models), **stage-exec** (instructions of the compiled recovery stage, executed by the Unicorn ARM core — either continuing the *exec* state, or in isolation against a declared synthetic scenario), **linux-exec** (instructions of the compiled Linux image continuing the *exec* state), **generic** (QEMU vexpress-a9: same binaries, different machine and DT, simulated PMIC), *static*, *upstream* (Linux v6.12), *derived*, *hyp*, **fixture** (host-built test data, explicitly identified).

| Part | Scope | State |
|---|---|---|
| 1 | Physical evidence reconciliation, Linux implementation preparation | complete |
| 2 | Reproducible kernel and image set, firmware-backed validation | complete (reference preserved bit for bit) |
| 3 | Recovery stage, instrumented boot, unified diagnostics, physical test preparation | **this report: complete offline** |
| 4 | Owner-approved physical experiments | not started |

## 1. Summary

* A **bare-metal recovery stage** now runs first on every experimental boot. Its default action is the PR #11 PMIC power-down after a fixed **15 s** window; Linux starts only after a **fresh, bounded press-and-release of the power key** (key seen released ≥ 1 s, press 0.08–2 s, finished before the deadline). After a PMIC long-press reset the same stage simply starts again. It reuses the physically demonstrated diag-2 sources **unchanged** (`pmic.c`, `timer.c`, `console.c`, `lib.c`, `fdt.c`, `export.c`, pinned by SHA-256).
* **Composite image** `[stage][pad to 4 KiB][unchanged zImage]` in one legacy uImage, accepted by the original U-Boot. Under the original firmware (*exec* → **stage-exec** → **linux-exec**) the recovery-mediated boot reaches `init_IRQ` with **every Linux boundary at the same address, identical region hashes and an identical decoded kernel log** as the direct Part 2 boot; at the zImage's first instruction **all general-purpose registers, CPSR, SPSR, the banked ABT/UND registers, VBAR and SCTLR equal the U-Boot handoff state** (only PC differs).
* **Four independently identifiable profiles** (R, L0, L1, L2) plus the offline direct baseline B and two controls; L0 embeds the Part 2 zImage byte for byte. All boot artifacts rebuild **bit for bit** (44 files, two clean builds).
* **Instrumented kernel (L1/L2)**: one small patch (5 hooks + one file) draws CP4–CP7 markers and appends CRC-protected checkpoint slots; firmware-backed execution shows the CP4/CP5 tiles pixel-exactly before `init_IRQ`; generic emulation shows CP4, CP5, CP6, CP7a, CP7, CP8 in order.
* **Unified diagnostics (L2)**: the A7DR same-boot record in a no-map reservation (S0/S1 snapshots by the recovery stage, R/CP checkpoint slots from three writers), the Linux A7DX export over the unchanged PR #11 QR transport, host decoding and a **three-way reconciliation** (emulation, previous physical capture, this run).
* **Linux termination** from `/init` with the diag-2 PMIC transport behind a strict `/dev/mem` allowlist; always attempted, once.
* **Windows tooling**: `ATM7039S-BareMetal.cmd` option 5 installs a profile only with an exact-hash owner approval; restore reverts every changed boot file; collect decodes and reconciles Part 3 exports.

## 2. Recovery architecture (`baremetal/recovery/`)

| Item | File | Notes |
|---|---|---|
| Entry stub, vectors, probe region, handoff | [start.S](../baremetal/recovery/start.S) | saves r0–r12, SP, LR, CPSR, SPSR and banked ABT/UND SP/LR/SPSR before any change; `linux_handoff` restores all of them, VBAR and the exact CPSR and jumps with a PC-relative load |
| State machine, screens, handoff validation, record | [main.c](../baremetal/recovery/main.c) | R0–R3 |
| Record format | [record.h](../baremetal/recovery/record.h) | A7DR schema 1 (§10) |
| Inventory (diag-2 rows by id, unchanged) | [inventory.py](../baremetal/recovery/inventory.py), [measurements.json](../baremetal/recovery/measurements.json) | 605 rows: 38 control, 605 S0, 138 S1 roles; no new address |
| Build, static checks, composite | [build.py](../baremetal/recovery/build.py), [rcv.ld](../baremetal/recovery/rcv.ld), [diag2-reuse.json](../baremetal/recovery/diag2-reuse.json) | stage at 0x8000 (42–68 KiB), descriptor at 0x8400, RAM [0x800000, 0xc00000) |
| Isolated emulator with scripted operator | [emulate.py](../baremetal/recovery/emulate.py) | reuses the diag-2 I2C1/PMIC models unchanged |

Sequence: R0 (CP15 control reads with inherited vectors in place → own vectors → T0 check; L2: S0 snapshot before any screen write) → payload check (descriptor CRC, zImage magic, start/end fields, CRC-32 over the embedded zImage, placement) and DTB check → R1 screen and countdown → R2 confirmation → (L2: S1, record finalised, one pre-Linux QR cycle) → R3 handoff validation → `linux_handoff`. Any refusal goes to the power-down path.

**Memory ownership.** Stage image [0x8000, ≤0x48000); payload at the next 4 KiB boundary (0x14000 for L0/L1, 0x19000 for L2); stage RAM [0x00800000, 0x00c00000) — above every decompressor and early-kernel region and below the initrd; after the jump Linux owns all of it (nothing remains resident; no secondary CPU is touched). Inherited framebuffer drawn; L2 writes the record region. Enforced statically (ELF bounds) and dynamically (emulator write/read hooks; continuation guard).

**Static checks** (build fails otherwise): reused diag-2 sources match their pins; no FP/SIMD, SVC/SMC/HVC/BKPT/UDF, Monitor switch; the only MCR is VBAR in `vbar_write`, called only by `rcv_main` (install) and `linux_handoff` (restore); every MRC is a generated CP15 stub or a fault-handler DFSR/DFAR read; device stores only in `i2c_write32`, called only from diag-2 `pmic.c`'s transport.

## 3. Operator input and countdown

**Historical input choice.** The initial review inferred that the handheld buttons use a GPIO matrix keypad (`/matrix_keypad@0`, GPIO 45–51, [rg35xx-board.md](../docs/rg35xx-board.md)) whose pins are muxed to JTAG/UART5 at handoff (*phys*, `gpio.mfp_ctl1`): reading them would need pin-mux and GPIO output writes, which are forbidden. For this recovery stage the reviewed input is the **power key** through the PMIC (`SYS_CTL2` bit 15, the key level), over the I2C1 read transaction diag-2 performed 60 times on this unit (*phys*). The pending-press flags (bits 13/14; bit 13 was already set at handoff, OBS-003 `0x2680`) are W1C and are never used. Identity first: no key sample is trusted until `SADDR == 0x00ca`.

The shipped Koriki #75 module later identified the D-pad as four active-low GPIOs on port C. The legacy matrix node does not identify that provider. The separate L0-INPUT development profile uses the four reviewed inputs after Linux starts. [Release evidence and mapping](../research/adb/computational/dpad.md)

**Rules.** 20 ms sampling. Armed only after ≥ 1 s continuously released; a press counts when it lasts ≥ 80 ms and ≥ 3 samples and ends with a release before the deadline; > 2 s is "held" (re-arming required); shorter is bounce; the deadline is checked before the sample (a press in progress at 0 s does not count); an unreadable sample or one whose configuration bits (`0x1fff`) differ from the first breaks arming, five in a row fail the input (power-down). The confirmation is press-and-release, so the key is released when Linux starts and when the power-down runs (a held key would trigger the ONOFF_LONG wake; before powering down the stage waits up to 10 s for a release).

**Time base.** diag-2 `timer_init` (T0 gate, EN, two differing reads) and a wrap-safe accumulator of 32-bit differences; T0 at **nominal** 24 MHz (firmware constant, not measured — §19). Failure modes: unverified at start → no launch, power-down after a bounded busy loop; 1000 identical consecutive samples → stopped; a step > 2 s between samples → abnormal; a fixed iteration cap on every loop. All lead to power-down.

## 4. Shutdown and safety gates

Identical to PR #11 ([power report](power-management-shutdown.md) §5): I2C1 gate/EN/divider, `SADDR 0x00ca`, `SYS_CTL1.EN_S1 = 1`, `SYS_CTL0.ONOFF_LONG_WK_EN` already set; masked read-modify-write with read-back of `SYS_CTL0 (0xffe0 → 0xe040)` and `SYS_CTL3 (0xc000 → 0)`, then `SYS_CTL1.EN_S1 = 0`; a step whose register already holds the target is not written; any failure stops before EN_S1; one attempt, "SHUTDOWN FAILED – NOT RETRIED" after 3 s. The write rows are the diag-2 inventory rows unchanged (tested). No voltage, regulator, charger, OTP or persistent long-press field is written. Battery power required (with a charger S4 is unavailable).

## 5. Composite image

`[stage (descriptor patched)][zeros to 4 KiB][zImage]`, legacy kernel header (load = entry = 0x8000, CRCs by `tools/legacy_uimage.py`). The descriptor holds profile, payload offset/size/CRC-32/SHA-256, timeout and the expected Linux build identity; its own CRC-32 is checked. The zImage is position independent (AUTO_ZRELADDR) and appended unchanged (checked byte for byte at build).

## 6. Recovery-to-Linux handoff

*stage-exec* in isolation (handoff check of every row, [test_part3_recovery.py](../tests/test_part3_recovery.py)) and continuing the original firmware ([part3-firmware-validation.json](../evidence/linux/part3-firmware-validation.json), `L0-equivalence-control`, `L0-confirmed`, `L1-confirmed`): at the zImage entry r0–r12, SP, LR, CPSR 0x600001d3 (SVC, A/I/F masked, ARM), SPSR, ABT/UND SP/LR/SPSR, VBAR and SCTLR (MMU, D- and I-cache off) equal the recovery-entry values. The stage never enables caches or the MMU, so no cache maintenance is owed; a DSB precedes the jump; VBAR is restored. Peripherals: the launch path reads only the CMU gates, T0, I2C1 CTL/CLKDIV and the PMIC (SADDR, SYS_CTL2); its only stores besides RAM are I2C1 transfer registers; no PMIC write occurs on the launch path (checked). Recovery-phase writes into the DTB, initrd and kinfo: none (observer). Expected differences from the direct boot: framebuffer pixels (recovery screens), the stage's own RAM, advancing counters, the I2C1 controller holding its last transaction.

## 7. Memory placement (actual artifacts)

`tools/part3_build.py` computes the plan from the real stage, zImage and decompressor ELF ([layout.json] per profile; all PASS). The head.S relocation destination depends only on `zreladdr` and the inflated size, so the relocated `restart` is **0x265c1c for every profile, exactly the Part 2 value**, and was reached at that address under the original firmware. Source [0x14000+0x0, …) and destination [0x265c00, …) do not overlap; the in-place decompressor BSS/stack moves up by the payload offset; stage RAM ends below the initrd (0x2000000) and lies above the relocated decompressor (end 0x379a60) and kernel BSS. Diagnostic record [0x0fd2c000, 0x0fd3c000): no overlap in any phase; survives U-Boot fixups (`/reserved-memory` preserved byte for byte, acceptance check, *exec*); no U-Boot, decompressor or kernel-image write reaches it (observer, *exec*).

## 8. Profiles ([specifications/part3-profiles.json](../specifications/part3-profiles.json), build: [part3-build-manifest.json](../evidence/linux/part3-build-manifest.json), build `p3-2a1a244fb5f8d`)

| Profile | uImage | ramdisk / DTB | kernel | difference from previous |
|---|---|---|---|---|
| B | Part 2 `4ea37b65…` | Part 2 | `l2-2fcc3f8ea0bac` | reference |
| R | 42,752 B `2d211b0a…` | (U-Boot loads them; unused) | none | recovery only; INERT halt on confirmation |
| L0 | 1,109,832 B `a7434c63…` | `1d772e5c…` / `790d968c…` | **Part 2 zImage byte for byte** | + recovery stage, + termination `/init`, DTB CPU0 only |
| L1 | 1,110,528 B `0cea32be…` | same / `fe2f3316…` | `l3-1c70d1e532283` (1 patch) | + checkpoint kernel and DT node |
| L2 | 1,131,008 B `ae3419e6…` | `707183bd…` / `cae84f81…` | `l3-1c70d1e532283` | + record reservation, S0/S1, full `/init` diagnostics and export |

Recovery build `r3-072b7b9f1b82a`; init `i3-ece3d14429ebb` (L0/L1, 28,076 B) and `i3-c1b55ae2825f1` (L2, 52,880 B); `uEnv.txt` unchanged from Part 2 for all. Controls (offline only): `L0-equivalence` (stage + all Part 2 files) and `L0-corrupt-kernel` (one zImage byte flipped, uImage CRCs recomputed).

**CPU description.** The L0/L1/L2 DTBs describe CPU0 only ([atm7039s-rg35xx-l0.dts](../linux/part3/dts/atm7039s-rg35xx-l0.dts), an explicit `/delete-node/` delta over the unchanged Part 2 DTS). *linux-exec*: the Part 2 `DT /cpu 2 nodes greater than max cores 1` warning appears in the direct boot and is **absent** for L0/L1 (and in generic emulation). The four-core topology remains in `linux/dts/atm7039s.dtsi` and the evidence; no secondary CPU is ever started.

## 9. Linux instrumentation (L1/L2)

[linux/patches/0001-atm7039s-boot-checkpoints.patch](../linux/patches/0001-atm7039s-boot-checkpoints.patch) (SHA-256 `e4867d3a…`, pinned in [linux/part3/lock.json](../linux/part3/lock.json); built by `CONFIG_ATM7039S_BOOT_CHECKPOINTS=y`, [l1-kernel.config](../linux/part3/l1-kernel.config); 0 compiler warnings). Hooks: after `mm_core_init` (`atm7039s_cp_init`: CP4 and CP5 recorded *late*, i.e. at the first point ioremap exists), after `init_IRQ` (CP6), after `time_init` (CP7a: initialised, no delivery claimed), first `do_timer` call (CP7: a tick advanced jiffies — delivery observed), fbcon takeover (CP8, record only). Without the `atm7039s,boot-checkpoints` DT node nothing is mapped or written. Mapping: `ioremap_wc` of the first 20 framebuffer scanlines (no-map memory, simplefb's attributes) and of the record; `wmb()` after each marker so it survives a hang; slots written marker-last with their own CRC; IRQ-safe. Initialization order unchanged; no device register is touched.

Markers: tile at x = 16·n; the 32-pixel word below a tile is complete only for the **rightmost (latest)** marker, because neighbouring words overlap (tiles are 16 px apart; Part 1 design) — the cumulative tiles show progress, the last word identifies the furthest checkpoint. *linux-exec*: CP4/CP5 tiles and the CP5 word pixel-exact before `init_IRQ`, no CP6/CP7 claimed there. CP0–CP3 (decompressor, head.S) are not instrumented (MMU-off/cache-on decompressor code would need assembly with register-clobber risk); they are covered by the firmware-backed execution only, and on hardware a stop there shows as "R3 screen, no tiles".

## 10. Diagnostic record (A7DR) and export (A7DX)

[record.h](../baremetal/recovery/record.h), parser [tools/diag_record.py](../tools/diag_record.py). 64 B header (magic, schema, sizes, profile, recovery and expected Linux build ids, inventory tag, flags; CRC over header + directory; immutable after the handoff), 4-entry directory, S0 and S1 measurement sections (diag-2 12-byte records; header with `MSEC` magic written **last**, own CRC), 64 checkpoint slots (marker 0xC5 written last, own CRC, writer recovery/kernel/userspace, time domain). A partially written section is "incomplete" without affecting the others; a torn slot ends the list (tests). Same-boot only.

Coherency: the stage writes with caches off; the kernel maps the no-map region write-combine; `/init` maps it with `O_SYNC` `/dev/mem`, which gives write-combine because `pfn_valid()` is true for no-map memory (*upstream* `arch/arm/mm/init.c`, `mmu.c phys_mem_access_prot`) — the same memory type, no cacheable alias; `STRICT_DEVMEM` allows it because no-map memory is not registered as "System RAM" (`for_each_mem_range` skips NOMAP in `request_standard_resources`). Verified in generic emulation (round trip of all slots).

A7DX: header + sections RECD (record copy), OBSV (`key=value`: identities, record validity and Linux-build match, S3/S4 uptime, monotonic time, timer interrupts, clocksource/event, consoles, meminfo, collection duration), LXMM (Linux-stage register reads), KLOG (last 16 KiB), IOMM (`/proc/iomem`), FDT_ (`/sys/firmware/fdt`) + SHA-256 trailer.

## 11. Measurement safety classification

Recovery (pre-Linux, S0/S1): only diag-2 C1–C4 rows that were read physically at this handoff point (OBS-003); probe-class CP15 rows and every C6 row are excluded; clock-gate prerequisites honoured. Linux stage ([linux-measurements.json](../linux/initramfs/part3/linux-measurements.json)): **110 passive-read** rows in blocks no Linux driver owns (CMU, SPS, DE/LCD, SD2/DMA status, I2C1 config, L2C/SCU config, pin-mux, three DRAM status words); **185 driver-owned** rows (GIC, Owl timer) never read — Linux-provided state used instead; **5 transaction** rows (PMIC via I2C1); everything else "not at this stage". `/init` checks every address against the table before touching it; missing/unsafe values are recorded with explicit status (`unsafe-at-stage`, `unsupported`, `not-attempted`, …), never zero.

## 12. Optical export

Frame protocol v1 unchanged; `export.c` compiled unchanged into the stage (pre-Linux record, frame checkpoint field 2) and into `/init` (A7DX, field 3, 3 cycles, `KDSETMODE KD_GRAPHICS` so fbcon does not draw over the frames, frame/cycle/progress/remaining seconds on screen). The decoder ([decode_capture.py](../baremetal/diag/decode_capture.py)) dispatches on the payload magic (A7CP diag-2, A7DR, A7DX), names the new checkpoints, reports unique/duplicate/missing frames and build ids per group, keeps every verified capture, and prints `DECODING FINISHED`. Termination never depends on decoding. Historical diag-2 captures decode as before (existing tests).

## 13. Reconciliation ([tools/part3_reconcile.py](../tools/part3_reconcile.py), rules [part3-reconciliation.json](../specifications/part3-reconciliation.json))

Per row: S0 vs emulation (`expected-capture.json`), S0 vs previous physical capture (OBS-003), S0→S1 (recovery), S1→S3, S3→S4 (Linux); classes exact-match, masked-match, expected-preserved, expected-transition (rule names owner and stage), naturally-changing, known-model-discrepancy, unexpected-change (with implication), missing, unsafe-to-compare, unresolved. Protected invariants: PLLs and DRAM (critical), gates/resets/dividers, display, power domains, SCU, PMIC bus config (high), L2C, pin-mux, storage/DMA idle (medium), PMIC wake/S-state (critical). Timing only inside one time domain. Output: JSON + summary.md. Test with a **fixture** built from OBS-003 values (S0) plus a planted PLL change and declared transitions: the PLL change is the only unexpected change (critical); unchanged rows are expected-preserved; a counter is naturally-changing ([test_part3_linux.py](../tests/test_part3_linux.py)).

## 14. Windows tooling

[baremetal/card.py](../baremetal/card.py) via `ATM7039S-BareMetal.cmd`: option 5 `prepare-part3` — package (CI zip or build directory) verified file by file against its manifest, the uImage must start with the recovery stage; **refuses unless `approvals.json` names this profile and every file hash** (another profile's or another build's approval is not enough; tested); then the PR #11 protections (card identity, typed drive letter, Koriki catalogue, raw boot region read-only, `boot.scr` absent), free-space check, verified backups, write-verify-rename of `uImage` (R) or all four files (L0–L2), numbered progress and a final DONE line. Restore reverts every changed file. Collect decodes, reconciles and writes `ATM7039S-part3-results-<time>.zip`. CI: Windows job runs the operator tests.

## 15. Offline execution results

| Run | Class | Result |
|---|---|---|
| Recovery tests (32: input timeline, held/stale/bounce/deadline, NACK and config change, timer wrap/stop/jump/absent, every PMIC gate, single attempt, corrupted kernel/descriptor/DTB, unsafe entry, R inert/re-entry, L2 record and optical round trip) | stage-exec (synthetic scenario) | all pass |
| Direct Part 2 | exec + linux-exec | `init_IRQ`, 9/9 Part 2 checks |
| R confirmed / timeout (PR #10 PMIC) / timeout (OBS-003 PMIC values) | exec + stage-exec | inert halt, no write / refusal (EN_S1 = 0 hypothesis), no write / SYS_CTL0 and SYS_CTL1 written in order, SYS_CTL3 skipped because the model already held S4 — then halt (power removal not modelled) |
| L0, L1 | exec + stage-exec + linux-exec | `init_IRQ`; all composite checks; L1 markers |
| L0-equivalence | same | identical to direct: addresses, registers, region hashes, kernel log |
| L0-corrupt-kernel | same | U-Boot accepts, stage refuses, no write, halt |
| L2 | exec + stage-exec | stops at the first S0 register the PR #10 models hold no value for (`scu.ctrl`, 0xb0020000): the guard never invents a value; no write before it. Its Linux side is the L1 kernel; its record path is covered in isolation and generically |
| Generic L0, L1, L2, L2-corrupt-record | generic | all pass ([part3-generic-emulation.json](../evidence/linux/part3-generic-emulation.json)) |

Modelled operator under the original firmware: the PR #10 PMIC model has no `SYS_CTL2` value (the firmware never reads it), so its configuration bits are a declared injection of the OBS-003 value `0x2680`, and bit 15 follows the declared press timeline in modelled T0 time. Every injection is listed in the evidence.

## 16. GIC and timer findings

No new execution beyond `init_IRQ` under ATM7039S-oriented models (optional objective, deferred): the PR #10 device models answer the original firmware's access patterns, not irq-gic/timer-owl's; adding speculative GIC/Owl-timer models would not be evidence. What Part 3 adds instead: CP6/CP7a/CP7 now distinguish "controller initialised", "timer initialised" and "interrupt delivered" on hardware; the L0 heartbeat reports `advancing`/`NOT-ADVANCING`; the S1 record captures GIC enable/pending/active and T0/T1 state immediately before the jump.

## 17. Generic ARM validation (not ATM7039S validation)

QEMU 8.2.2 vexpress-a9, [qemu-vexpress-a9-part3.dts](../linux/emulation/qemu-vexpress-a9-part3.dts). L0: unchanged zImage, CPU0-only DT (no CPU warning), `/init` report, three heartbeats with advancing interrupts, simulated power-down after exactly three PMIC writes (labelled SIMULATED; not a power-off). L1: checkpoint node found. L2: a record written by the **real recovery stage** (isolated run) is injected; the kernel appends CP4, CP5, CP6, CP7a, CP7, CP8 and `/init` CP9, CP10a, CP10, CP11 after R0–R3, all CRCs valid, S0/S1 untouched; the A7DX export is recovered from captured screens (frames, manifest SHA-256, trailer) and contains RECD/OBSV/LXMM/KLOG/IOMM/FDT_; userspace validated the record and the Linux build match. Corrupted record: the kernel refuses it, `/init` reports it invalid, export and termination still run.

## 18. Reproducibility

Two clean builds (different output and kernel object directories, `-j4`/`-j2`): identical identity `p3-2a1a244fb5f8d`, **44/44 files identical** (every boot file of every profile, stage binaries, L1 zImage, `/init` binaries, DTBs) — [part3-reproducibility.json](../evidence/linux/part3-reproducibility.json). Both builds first require the Part 2 reference to equal the committed manifest (it does). **Cross-environment:** the fresh GitHub `ubuntu-24.04` runner rebuilt the final build twice with the identical identity `p3-2a1a244fb5f8d` and identical image hashes (CI run 46824042519; also for the previous stage revision, run 46821072489); the CI job `part3-profiles` repeats both builds for every push and uploads `atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION` (90 days); afterwards `python tools/part3_build.py build` reproduces the same bytes. The Part 2 reference is untouched: `linux/build-lock.json`, `tools/linux_build.py` and all its identity inputs are unchanged and `check-reference` passes.

## 19. Remaining uncertainties

* PB-1: the recovery stage has never run on the handheld (failure before it runs — U-Boot rejecting the card, a fault before R1 — is outside its control). Power removal is operator-observed only.
* The T0 rate (24 MHz nominal); the countdown and every bare-metal duration are nominal. Part 4 measures it from the video (README).
* Whether repeated I2C1 PMIC reads at 50 Hz behave on hardware as the 60 reads of diag-2 did (same transport; volume differs).
* GIC and Owl-timer behaviour under Linux (CP6/CP7), simplefb on the inherited scanout, Cortex-A9 cache behaviour (not modelled offline).
* Review history: the first CI run flagged that the power-down path read `SYS_CTL2` once before confirming the PMIC identity (a read, but against the stated rule); every `SYS_CTL2` read now goes through the cached identity check (stage `r3-072b7b9f1b82a`, test `test_pmic_identity_mismatch_no_write`).
* L2's S0 snapshot under the original firmware is limited by the PR #10 models (first unmodelled register 0xb0020000).
* The Linux termination's ATM7039S backend has only run against models; physical I2C1 ownership under Linux is by construction (no I2C driver), not observed.

## 20. Physical qualification requirements (Part 4 experiment A)

Profile R, battery power, the eight steps in [README](../baremetal/recovery/README.md): startup, power-down without confirmation, normal power-on afterwards, rejection of a held key, inert halt after a confirmed press, PMIC reset into recovery, power-down after release, restored card boots Koriki. Only then is PB-1 resolved and a Linux profile proposed. Readiness: [linux-bringup-readiness.json](../specifications/linux-bringup-readiness.json) `PB-1.recovery_status` = implemented / offline validated / physical qualification pending / not passed.

## 21. Proposed Part 4 sequence

A (R, recovery qualification) → B (L0, first minimal Linux; needs A and an exact-hash approval) → C (L1, only if B stops before the console or for confirmation) → D (L2, full hardware-state record, after L0 behaved). Decision tree in the README. **Recommended first operator action in Part 4:** owner review of this report and of the R image `2d211b0a745fb239ff772ba701a50b198abec318db953fcc9d3fc3babf623c46`, then an approval entry for profile R only and experiment A.

## Verification

| Command | Result |
|---|---|
| `python tools/linux_build.py build --clean` + `check-reference` | identical to `l2-2fcc3f8ea0bac` |
| `python tools/linux_uboot_acceptance.py … suite --continue-into-linux --deep` | Part 2 reproduced (7/7, 9/9) |
| `python tools/part3_build.py build` ×2 + `compare` + `verify` | identical, PASS |
| `python -m unittest tests.test_part3_recovery tests.test_part3_linux tests.test_part3_operator` | pass (32 + 11 + 9) |
| `python tools/part3_validate.py --firmware-dir FW` | 9/9 branches PASS |
| `python tools/part3_generic_emulation.py` | 4/4 PASS (generic only) |
| full `python -m unittest discover -s tests` | see the PR description |
