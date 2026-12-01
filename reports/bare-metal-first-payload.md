# First independent bare-metal payload (PR #11, part 1)

**Status: offline build and verification complete; first physical execution successful on 2026-12-01.** See the [physical observation record and sanitized card logs](../baremetal/physical/2026-12-01/README.md). Long-press shutdown failed; further bare-metal testing is on hold pending a reviewed safe stop method. The original offline analysis and pre-test hypotheses below are retained for provenance. "Emulated" means original firmware instructions or our payload executed under declared models.

Operator guide: [baremetal/README.md](../baremetal/README.md). Source: [baremetal/](../baremetal/).

**Follow-up (part 2):** the shutdown anomaly is analysed in [power-management-shutdown.md](power-management-shutdown.md) (most probably the ATC2603C hardware long-press *reset*, default 8 s; not yet measured on this unit), and the second-generation diagnostic that measures it is described in [bare-metal-diagnostic-runtime.md](bare-metal-diagnostic-runtime.md). This report and the 2026-12-01 record are otherwise unchanged.

## 1. Objective

Run independently written ARM instructions on the original RG35XX (ATM7039S) through the unmodified stock boot chain, and make their execution visible by drawing a distinctive picture into the framebuffer that U-Boot already set up. Boot ROM, loader, DRAM initialization, app.bin and U-Boot stay original. Only the final payload (`/uImage`) is replaced.

## 2. Selected execution mechanism

The stock path loads one file per role from FAT partition 1 of the TF1 card (SD2, `0xb0238000`): `uEnv.txt`, then `uImage` → `0x7fc0`, `ramdisk.img` → `0x1ffffc0` and `kernel.dtb` → `0x03800000`. It then runs `bootm 0x7fc0 0x1ffffc0 0x03800000` ([readiness §2](modern-linux-bringup-readiness.md)). Koriki's `uEnv.txt` sets only `os_type` and `bootargs`, and `boot.scr` is absent.

The payload replaces **only `/uImage`**. It is wrapped in a legacy image whose class is identical to the stock kernel's. The ramdisk and DT are the known-good files, kept because `bootm` is invoked with all three addresses.

| Requirement | Stock kernel (accepted, PR #10 handoff) | Diagnostic image | Basis |
|---|---|---|---|
| Magic | `0x27051956` | same | header |
| Header CRC | checked by `bootm` | `0xad6d6456`, valid | header; emulated |
| Data CRC | checked ("Verifying Checksum ... OK") | `0x79c4dcaf`, valid | console; emulated |
| Architecture | ARM (2) | ARM (2) | `image_check_target_arch` |
| OS | Linux (5): `do_bootm_linux` path, r0/r1/r2 handoff | Linux (5) | the payload ignores r0–r2 |
| Type / compression | kernel (2) / none (0) | same | — |
| Load = entry | `0x8000`. Data at `0x7fc0 + 64` already sits at the load address, so U-Boot uses it in place ("XIP Kernel Image") | `0x8000` | console |
| Size | 5,541,408 bytes | 228 bytes (image 292 bytes) | no minimum-size check observed |
| Signature / FIT | none observed | none | PR #10 |
| Companion files | `ramdisk.img`, `kernel.dtb` | unchanged | `bootm` arguments |

**Emulated acceptance (E3).** `baremetal/uboot_accept.py` runs on the pinned Koriki v1.0 image (SD2, modeled 256 MiB) and works in four steps:

1. It runs a **fresh** verified replay to checkpoint I. The record is `8f0259c6…`, and `verify_live_state` passes. No reused checkpoint state is used (see E4).
2. It releases the machine through the standard `ContinuationGuard`, with all six capabilities.
3. It reads the card through a declared overlay. In the overlay, the `/uImage` directory entry has the new size, and the first data cluster of the existing chain holds the 292-byte image. Every other sector is the verified image.
4. The original command loop then runs to `0x8000`.

Results ([record](../baremetal/uboot-acceptance-result.json)):

* The run took 1,708,504 blocks and needed no intercepted routine. The guard recorded 0 violations.
* The console shows: `reading uImage` / `292 bytes read` / `Image Name: ATM7039S fb-diag 1` / `Data Size: 228 Bytes` / `Verifying Checksum ... OK` / `XIP Kernel Image ... OK` / `Starting kernel ...`.
* At the boundary, pc = `0x8000`, in A32 and SVC mode. IRQ, FIQ and asynchronous aborts are masked. MMU, D-cache and I-cache are off (SCTLR `0x00c5087a`). r0 = 0, r1 = 0, r2 = `0x03800000`. This is identical to the stock handoff.
* The 292 bytes at `0x7fc0` equal the image file.
* Between checkpoint I and the jump, U-Boot writes MMIO only on the expected paths. A fresh firmware-backed replay with per-event accounting (2026-12-01) counted 1,603 UART TX writes (console), 340 writes to the read-only SD2 backing model and 248 to the modelled MMC FIFO-to-RAM DMA, across 14 addresses. No write needs review, and there are 0 guard violations. The CPU makes no store into the framebuffer. The historical result (SHA-256 `ea2d759a…bc47`, in `format_history`) listed no addresses because it subtracted cumulative address sets; that never meant zero MMIO writes. Every other field reproduced unchanged.

This shows that the original U-Boot accepts the image **under the emulation models**. It does not prove physical acceptance. The physical card's cluster placement after a Windows file replace may differ, but U-Boot uses the same FAT semantics either way.

## 3. Execution contract used

The payload is designed around the reference handoff above. It relies only on these properties:

* Entry at `0x8000` in A32 state, privileged.
* MMU off, so a physical address is the address used.
* The D-cache is off.

It masks A, I and F again itself (`cpsid aif`), because no exception handler exists. It uses no stack and does not read r0–r2. It reads no memory at all: every constant is built with `MOVW`/`MOVT` or immediates. It never returns to U-Boot.

## 4. Evidence for the framebuffer choice

| Property | Value | Evidence |
|---|---|---|
| Physical address | `0x0fc00000` = DMM size (floor 256 MiB) − 4 MiB | exec: U-Boot `memset(0x0fc00000, 0, 0x12c000)` then the splash fill (slot 19), [layout](../docs/boot-memory-layout.md) |
| Scanout address register | VIDEO0 layer address `0xb02e0430 = 0x0fc00000` in the model's register state at I | exec: register words written by U-Boot's display path ([record](../baremetal/uboot-acceptance-result.json) `display_registers_at_I`). The register name comes from the PR #9/#10 register table. The value is the only register word equal to the framebuffer base |
| Width × height | 640 × 480 | exec: `0xb02e0404`/`0408`/`0124` and LCD `0xb02a0004` = `0x01df027f` ((479 << 16) \| 639). phys: OBS-001 `owlfb` 640×480 (vendor Linux) |
| Depth / stride | 32 bpp, 2560 bytes per row | exec: `0xb02e0448 = 0x140` (320 × 8 bytes, consistent with the stride). Extent `0x12c000` = 640 × 480 × 4. phys: OBS-001 32 bpp, stride 2560 |
| Alignment | 1 MiB aligned, so also 4 KiB aligned | arithmetic |
| Active extent vs. carve-out | Active `[0x0fc00000, 0x0fd2c000)`. The 4 MiB carve-out `[0x0fc00000, 0x10000000)` also covers U-Boot's own text, BSS and page table | exec |
| Display initialized before handoff | Yes, in the reference path (splash drawn at slot 19, before checkpoint I) | exec |

## 5. Unresolved framebuffer assumptions (testable hypotheses)

* **Pixel format and channel order.** We assume the word layout `0xAARRGGBB` with alpha `0xff`. `VIDEO0_CFG = 0x28000001` and `0xb02e0458 = 0xff` were not decoded. The picture is designed so that a red/blue swap still reads unambiguously: the white square in the top-left corner fixes orientation, so a swap cannot be confused with a mirror image.
* **Scanout persistence.** No display register is written after checkpoint I, and `cleanup_before_linux` only masks interrupts and maintains/disables caches and the MMU (exec; static, [stock boot chain](stock-boot-chain-reconstruction.md)). In the model, the display is therefore still configured at the jump. The DE/LCD hardware is not modeled, and "HDMI absent" is a model input, so physical scanout at that moment is a hypothesis. The physical test checks it.
* **DMA visibility.** We assume the display engine reads DRAM directly with no cache in between. See §7 for why CPU stores reach DRAM.
* **Memory size.** The address assumes 256 MiB, as physically observed in OBS-001. On a 512 MiB unit, U-Boot would place its framebuffer at `0x1fc00000`. The writes would then land in unused RAM (still harmless) and would not be visible.

## 6. Payload implementation

ARM assembly, [baremetal/fb_diag.s](../baremetal/fb_diag.s) (≈110 lines with comments), 57 instructions, 228 bytes. The whole program in plain terms:

1. Mask interrupts and aborts.
2. Load the framebuffer base, five colours and the stride into registers.
3. For y = 0..479, set the write pointer to base + y × 2560. For x = 0..639, choose a colour:
   * white for the 8-pixel border or the 48 × 48 square at (16..63, 16..63);
   * black/white checkerboard parity inside the centred 192 × 192 square;
   * otherwise red (x < 213), green (x < 428) or blue.

   Then store one word with `str r3, [r5], #4`. This is the program's only memory access.
4. `dsb sy`, so every store has completed.
5. `b .`: the program loops on one instruction for ever. It makes no memory or peripheral access, touches no watchdog, PMIC or power control, and does not reset.

The expected picture ([reference rendering](../baremetal/expected-pattern.png), produced from [baremetal/pattern.py](../baremetal/pattern.py), which is written from the specification and not from the assembly):

* an 8-pixel white border;
* a white orientation square at the top left;
* red | green | blue vertical bands;
* a centred black/white checkerboard of 32-pixel squares.

## 7. Memory ordering and caches

U-Boot enters the payload with SCTLR.M = 0 and C = 0 (exec). In the ARMv7-A VMSA, with the stage 1 MMU disabled, data accesses are Strongly-ordered (ARM ARM, *VMSA behavior when stage 1 address translation is disabled*). They therefore bypass L1, and because they are non-cacheable, the outer PL310 as well. No cache maintenance is needed, and none is done. A final `DSB SY` waits for all stores to complete before the terminal loop. The payload does not enable or reconfigure the caches, MMU, interrupts, clocks or any peripheral.

**Limitation.** If the physical CPU state at the jump differs from the emulated one (for example, the D-cache left on), stores could stay in cache and the picture would not appear. That would show up as outcome 4, not as a safety problem.

## 8. Build and packaging

| Item | Value |
|---|---|
| Command | `python baremetal/build.py` (`--toolchain gnu` for GNU binutils) |
| Reference toolchain | LLVM 18.1.3 (`llvm-mc`, `ld.lld`, `llvm-objcopy`) |
| Cross-check | GNU binutils 2.42 (`arm-none-eabi-as/ld/objcopy`) produces byte-identical `fb_diag.bin` and `fb_diag.uimg` |
| Packaging | Python `struct` + `zlib.crc32`, equivalent to `mkimage -A arm -O linux -T kernel -C none -a 0x8000 -e 0x8000 -n "ATM7039S fb-diag 1"` with timestamp 0 |
| Outputs | `fb_diag.o`, `.elf`, `.map`, `.bin`, `.dis`, `.uimg`, `expected-pattern.png` and `build-manifest.json` in `baremetal/out/`, which is not committed |
| Payload | 228 bytes, SHA-256 `6e16c578e904cb6ed3985dd3c106964c7398bd65af4ecbf9871532c7f6a8b696` |
| Image (`uImage`) | 292 bytes, SHA-256 `47afebfd94a2a8abef70a8729d383af97897c89938df7847ff34ae64bd1bb6f9` |
| Committed identity | [baremetal/manifest.json](../baremetal/manifest.json) (identities and the full disassembly). A build that differs fails |
| Distribution | Generated binaries are not committed. CI rebuilds the payload, requires the committed identity, runs it in isolation and uploads the `bare-metal-payload` artifact. The operator tool accepts only the manifest's SHA-256 |
| Baseline | Koriki v1.0 (image `d5bd3007…`). The replaced card file is `/uImage`, SHA-256 `1b792401…`, 5,541,472 bytes |

Static checks in `build.py` (all pass):

* the ELF is a 32-bit little-endian ARM `ET_EXEC` with entry `0x8000`;
* there is one R+X `PT_LOAD` at `0x8000`, and its bytes equal the raw binary;
* the only allocated section is `.text`;
* there are no undefined symbols and no dynamic or relocation sections;
* every word decodes as an A32 instruction from a 17-mnemonic allowlist;
* there is exactly one memory instruction, the post-indexed `str`, and no CP15, SVC, BX, LDR or LDM/STM;
* the last instruction is the branch-to-self;
* the legacy header fields are correct and both CRCs are valid.

## 9. Executable memory layout

| Range | Content |
|---|---|
| `[0x7fc0, 0x8000)` | Legacy header (not executed) |
| `[0x8000, 0x80dc)` | Code (`_start`, `row`, `pixel`, `checker`, `bands`, `store`) |
| `0x80dc` | `dsb sy` |
| `0x80e0` | `halt: b halt` |
| — | No data, BSS, stack or literal pool |
| `[0x0fc00000, 0x0fd2c000)` | The only written range: 307,200 aligned word stores, each address once |

The written range does not overlap:

* the payload, the DT `[0x03800000, 0x03808000)` or the initrd;
* kinfo `[0x0fb00000, 0x0fc00000)`;
* U-Boot's relocated image `[0x0ff05000, …)` or its page table `[0x0fff0000, 0x0fff4000)`.

It lies inside U-Boot's own LMB reservation `[0x0debd4b8, 0x10000000)` and inside 256 MiB. It is exactly the region U-Boot itself cleared and filled, not the whole 4 MiB carve-out. The highest address is `0x0fd2bfff`, so nothing near 2³² is touched and nothing can wrap.

## 10. Offline verification results

| Check | Result | Kind |
|---|---|---|
| Isolated execution (`baremetal/emulate.py`, Unicorn A32). Only the code page and the exact framebuffer are mapped | PASS: 7,383,234 instructions, terminal loop at `0x80e0` reached, 0 fetches outside the payload, 0 data reads, 307,200 writes, all aligned 4-byte, inside the extent, each pixel exactly once. First write `0x0fc00000`, last write `0x0fd2bffc`. CPSR still SVC with A/I/F masked | emulated payload |
| Pattern | Framebuffer SHA-256 `29476b72…` equals the independent specification (`pattern.py`) and 26 hand-picked pixel probes | emulated payload |
| Negative control | The row limit is patched to 484. The harness reports an out-of-range access and no terminal state | harness check |
| Static and ELF checks | PASS (§8) | static |
| Build reproducibility | LLVM 18 and GNU 2.42 give identical bytes. Repeated builds are identical | build |
| Original U-Boot acceptance | ACCEPTED (§2) | emulated original firmware |
| Operator tool | The prepare/restore cycle, refusal on a wrong confirmation, a baseline mismatch, `boot.scr`, a failed raw check, an unreviewed image or no card, and reading the image from the artifact zip are all verified on a simulated card | unit tests |
| Repository validation | `validate_research.py affected --base origin/main` selects quick-level tooling checks only (no firmware experiments). Its listed tests and commands pass | tooling |

The isolated run and the U-Boot acceptance are separate results. Neither alone shows that the physical device will display the picture.

## 11. Original physical test risks and controls (historical)

| Risk | Control |
|---|---|
| Wrong card modified | The card is identified by bus, system-disk exclusion, size and the exact Koriki partition geometry and labels (`tools/v3lab/disks.py`). An ambiguous result means stop. The operator must type the drive letter |
| Baseline differs | `ramdisk.img`, `kernel.dtb`, `uEnv.txt` and the original `uImage` must equal the catalogue, and `boot.scr` must be absent. A read-only raw check covers the loader region, U-Boot and `SFVD`. Any mismatch means stop before writing |
| Firmware write-back | The only firmware-initiated card write (app.bin `bootloader.ini` rewrite) requires `SFVD` to be missing, and the raw check verifies it is present. Linux never runs, so no Koriki boot script writes to the card |
| Corrupted replacement | The new image is written as `uImage.new` and verified, then renamed. `uImage` is verified again after the rename |
| Loss of the original | Before any write, the original is backed up on the computer and verified against the catalogue. Restore verifies the result against the catalogue |
| Unsafe memory writes | Only the active framebuffer is written (§9) |
| Unsafe hardware operations | No MMIO, PMIC, clock, voltage, DRAM, watchdog or storage access. No changes to cache, MMU or interrupt configuration beyond re-masking |
| Device stays on | Forced power-off by a ~10 s power-button hold. It is **not verified** on this unit with no OS running. Fallback: let the battery drain on a hard surface. The payload performs no storage writes; broader device and filesystem risks were not measured. The long-press stop method failed during physical testing. Never open the device |
| Administrator rights | Needed only for one read-only 4 MiB raw read (Windows allows raw disk reads only for administrators). It runs in a separate elevated helper (`tools/v3lab/elevate.py`). Writing the FAT file needs no administrator rights |

## 12. Original expected physical observations and pre-test prerequisites (historical)

The outcomes and the observation record are in the [operator guide](../baremetal/README.md#3-what-the-result-means):

1. the exact picture;
2. the right layout with wrong colours;
3. a distorted picture;
4. the boot logo unchanged (ambiguous);
5. a blank screen (ambiguous);
6. unexpected behaviour (stop).

An unchanged splash or a blank screen does **not** show that the CPU failed to run the payload.

Original prerequisites before the completed physical test (not authorization for another run):

1. The owner reviews and explicitly approves the test.
2. The `bare-metal-payload` artifact is downloaded from the PR's CI run. The tool verifies its SHA-256.
3. The spare Koriki v1.0 card from V3 is available. Its baseline is checked automatically.
4. The owner accepts the forced power-off as the stop method (unverified on this unit; battery drain is the fallback).

## Deferred (not part of this assignment)

* Decoding the DE pixel-format and alpha fields.
* A second payload variant for 512 MiB units.
* Any display-register access.
* Use of the result for a `simple-framebuffer` channel (readiness §6.1(c)). The observed result now supports evaluating this option; Linux console operation remains untested.
