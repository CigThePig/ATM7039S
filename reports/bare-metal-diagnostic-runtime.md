# Second-generation bare-metal diagnostic runtime "diag-2" (PR #11 part 2)

**Status: offline implementation verified; first physical run successful on 2026-12-01.** [Physical closeout and evidence](../baremetal/physical/2026-12-01/diag2-results.md) records the verified capture and owner-attested shutdown. The original analysis below remains the pre-test design; predictions are not physical observations unless linked to the capture. The first-generation payload (`fb_diag`, image `47afebfd…`) and its [2026-12-01 physical record](../baremetal/physical/2026-12-01/README.md) are unchanged and still reproduce byte-identically (`python baremetal/build.py`).

Operator guide: [baremetal/diag/README.md](../baremetal/diag/README.md) · power research: [power-management-shutdown.md](power-management-shutdown.md) · allowlist: [measurements.json](../baremetal/diag/measurements.json) · expected capture: [expected-capture.json](../baremetal/diag/expected-capture.json).

## 1. What diag-2 is

An independently written ARM program (assembly entry stub, freestanding C, a vendored MIT QR encoder and a public-domain 8×8 font) loaded by the unmodified stock chain exactly like the first payload: legacy uImage, OS Linux, load = entry = `0x8000`, replacing only `/uImage` on the spare Koriki v1.0 card. It:

1. saves the inherited CPU state before changing anything;
2. reads a reviewed allowlist of 662 measurements (CPU/CP15, the U-Boot device tree, vendor kinfo, loader structures in SRAM, MPCore/GIC/timers/watchdog, clocks, power domains, GPIO/pinmux, DRAM controller and PHY, display, SD2/DMA, UART3, I2C1, PL310 and — profile `full` only — 60 PMIC registers over I2C1);
3. shows progress, three summary pages and machine-readable QR frames;
4. terminates: profile `full` runs the reviewed PMIC power-down once ([power report](power-management-shutdown.md) §5); profile `readonly` halts.

Two images are built from one source tree; the operator default is `full`.

| Item | full | readonly |
|---|---|---|
| Access classes | C1–C5 | C1–C3 (no I2C code linked: static check) |
| Payload / image size | see [manifest.json](../baremetal/diag/manifest.json) | same |
| Termination | PMIC S4 power-down, once | WFI halt |

## 2. Architecture and memory ownership

| Range | Owner | Content |
|---|---|---|
| `[0x8000, 0x8180)` | `.entry` (RWX) | entry stub + `entry_save` (38 words). The PC-relative store of R0 needs a writable word next to the code; MMU is off, so there is no protection to lose |
| `[0x8180, image end)` | `.text` | vectors (32-byte aligned), **probe region** (`probe_read32`, `i2c_write32`, `vbar_write`, `cpu_wfi_halt`, 54 generated CP15 stubs), C code |
| image end … `< 0x80000` | `.rodata`, `.data` | constants, font, inventory tables |
| `[0x00100000, 0x002e0000)` | `.bss` | capture buffer (160 KiB), blob area, LZ stream, QR symbols (200 × 1178 B), work buffers |
| `[0x002e0000, 0x00300000)` | stacks | UND 32 KiB, ABT 32 KiB, SVC 64 KiB |
| `[0x0fc00000, 0x0fd2c000)` | framebuffer (inherited) | the only RAM written outside the runtime's own ranges |

All of it lies below U-Boot's LMB reservation `[0x0debd4b8, 0x10000000)` in memory the stock kernel itself occupies (`[0x8000, 0x55a000)` and its BSS/page tables), and outside the DTB, initrd, kinfo and framebuffer. Read-only regions: the validated DTB `[r2, r2+totalsize)`, kinfo `[0x0fb00000, +0x388)`, SRAM AFI/INI/boot code. The isolated emulator enforces these bounds on every access ([§10](#10-offline-verification)). The linker map is `out/diag2-<profile>.map`.

Execution order and risk tiers: CPU/CP15 → install own vectors → time base → RAM blobs → **stage A** (MPCore, GIC, timers, watchdog, CMU, SPS, GPIO, pinmux) → **checkpoint-A export** (one QR cycle, so stage-A data is preserved even if a later read hangs the bus) → **stage B** (DRAM controller/PHY, display, SD2/DMA, UART3, I2C1, PL310) → PMIC → final export (3 cycles with summary pages) → termination. A measurement failure is recorded and the run continues.

## 3. Initial CPU-state capture

`start.S` stores R0 PC-relative (`str r0, [pc, #…]`), then R1–R12 through R0, then SP, LR, CPSR and (if the mode has one) SPSR, then the stub's own address (`adr`). It then masks A/I/F and reads the banked SP/LR/SPSR of FIQ (and R8–R12_fiq), IRQ, ABT and UND with `cps` mode switches, returning to SVC. Only then does it set its own stacks, clear `.bss` and call C. C reads every non-faulting CP15 row (including **VBAR**) before writing VBAR, then reads the fault-protected rows (SCR, SDER, NSACR, MVBAR) under the runtime's own undefined-instruction handler.

Not captured, by design: the inherited stack contents; Monitor-mode registers (UNPREDICTABLE from Non-secure state); FP/VFP identification (needs CPACR/FPEXC changes); the flags/mode before `str` (unchanged by it); CPSR.A/I/F *before U-Boot* (only at entry). The values of R0 and the CPSR are direct observations; nothing is reconstructed.

## 4. Measurement inventory

[measurements.json](../baremetal/diag/measurements.json) is generated from [inventory.py](../baremetal/diag/inventory.py) and is the only way the C code can name hardware: `build.py` generates `measurements.h` and the CP15 stubs from it. Each row has a stable id, name, purpose, address or CP15 encoding, width, access class, clock-gate prerequisite, semantics, side effects, evidence keys (resolved in `sources`), priority and status. Predicted values are *not* in the inventory; they are in the expected capture.

| Section | Rows | Prerequisite | Main purpose |
|---|---|---|---|
| cpu (entry/banked/CP15) | 89 | none / fault handler | handoff contract, security state, caches, SMP bits |
| ram, sram (blobs) | 5 | DTB validation, `/memory` = 256 MiB for kinfo | final DTB, vendor DVFS table, AFI/INI/boot code |
| mpcore, gic, timers, watchdog | 208 | `CBAR == 0xb0020000` read from the CPU | IRQ quiescence, SMP state, watchdog/restart hypothesis, time base |
| cmu, sps | 56 | none (clock controller) | clock tree, gates, resets, power domains |
| gpio, pinmux | 32 | GPIO gate (data registers) | pinctrl compatibility |
| dram | 119 | DDRCH0 gate | final uPCTL timing, PUBL lane training results (DQSTR/DQTR/GSR), ZQ, DMM |
| display | 28 | DE / LCD0 gates | scanout address, layer format, timings |
| storage | 44 | SD2 / DMAC gates | outstanding SD/DMA work at handoff |
| uart, i2c, l2c | 21 | UART3 / I2C1 gates | earlycon state, PMIC bus readiness, outer cache config |
| pmic | 60 | full profile, I2C1 ready, SADDR = `0x00ca` | power-button configuration, wake flags, regulators readback, battery/charger ADCs |

22 accesses are **excluded** with reasons in the same file (e.g. GICC_IAR acknowledges; SD/UART/I2C data ports pop FIFOs; the CHIPID/eFuse block needs a key transaction and could expose a unique identifier; PMIC eFuse, RTC and pending registers; any regulator write; CP15 writes other than VBAR).

## 5. Access classes and safety rules

C1 architectural read · C2 verified RAM read · C3 reviewed non-destructive MMIO read · C4 active peripheral transaction (I2C1 PMIC reads) · C5 approved termination write · C6 excluded. For every C3 row: 32-bit aligned word reads of configuration/status registers only; FIFO/data ports, acknowledge registers and command registers' side effects excluded; the block's CMU clock-gate bit is read first and a gated block is skipped (`skipped-gate`); register existence comes from firmware use (loader trace, U-Boot model) or documented layouts (ARM TRMs, mainline drivers). A data abort or undefined instruction inside the probe region is recorded and execution resumes after the faulting instruction; outside it the runtime stops with a red screen. **A fault handler cannot recover a hung bus**: exception handling is not used to justify any speculative access, and the risk ordering in §2 limits what a hang would cost. `ISR.A` is read after the MMIO stages to detect a pending asynchronous abort (CPSR.A stays masked).

## 6. Optical export protocol v1

Capture format v1 (header, 12-byte records with raw value, status, sample index and T0 timestamp; blobs with CRC-32; SHA-256 trailer) is documented in [capture_format.py](../baremetal/diag/capture_format.py). The capture is LZ-compressed (simple documented byte format), split into 640-byte frames with a 16-byte header (magic, protocol version, frame type, capture id, index, count, length, checkpoint) and CRC-32, and shown as QR version 20, error correction M, 4 px per module with a 4-module quiet zone (420 × 420 px). Frame 0 is a manifest (lengths, compression, profile, flags, SHA-256 of the capture, build id, inventory tag). Each frame is shown ~0.9 s; checkpoint A once, the final capture three times, with frame number, cycle and capture id beside the symbol. The capture id is derived from timer values (not a device identifier). No serial number, MAC or eFuse is captured.

Host side: [decode_capture.py](../baremetal/diag/decode_capture.py) reads photos and videos (zxing-cpp, OpenCV fallback), rejects foreign/corrupt symbols by CRC, merges duplicates, reports missing frames per checkpoint, verifies the manifest SHA-256 and the capture trailer, and writes `capture.bin`, decoded JSON (raw values kept separate from the parsed DTB) and the blobs.

**SD-card export: deferred.** It would need SD2 controller programming, card commands and a filesystem write from bare metal — a new class of writes to the very card that holds the boot files. The optical path carries the expected capture (~10–40 KB) in tens of frames, so SD export is not needed for the first session.

## 7. Framebuffer console

Inherited display configuration unchanged. 8×8 font drawn 1×2 (80×30 cells) for text, 2×2–4×4 for headings; hexadecimal and decimal formatting; colour-coded status bar: blue *initialising*, yellow *capture in progress*, green *capture complete* / orange *complete with faults*, blue *QR export*, cyan *export complete*, magenta *shutdown initiated*, red *failed* / *shutdown failed*. Pages: summary (counts, CPU ID, handoff registers, DTB, bootargs, watchdog/timers, PMIC power-button/wake registers, time base, elapsed seconds), clocks/DRAM, display/storage/GIC. No button input; page cycling uses the time base below. Every pixel store is bounds-checked; the emulator re-checks.

**Time base.** The SoC timer T0 (`0xb0168010`) is used if its gate and EN bit are set and it advances between two reads; its 24 MHz rate is the firmware's constant, not a measurement. Page 1 shows elapsed seconds so the operator's video timestamps can check the rate. **Known limitation (deferred):** `elapsed_ms()` subtracts two 32-bit T0 samples, so at 24 MHz the displayed total wraps every ~178.96 s; a value shown after a longer run is the true elapsed time modulo that period. It is a display-only value (not a capture record), the physical run did not record it, and short waits and transfer timeouts are unaffected. A correct fix needs a wrap-tracking timebase sampled at least once per period, which would change the payload identity again; it is deferred until a revised payload is next built for hardware. Otherwise a bounded busy loop is used and marked unverified. Every wait has an iteration cap.

## 8. Windows workflow

`ATM7039S-BareMetal.cmd` (unchanged safeguards: explicit card identification, system-disk exclusion, typed drive letter, catalogue hashes of the boot files, read-only raw check of loader/U-Boot/SFVD, verified backup, reviewed-image SHA-256):

1. **Prepare** — installs `diag2-full` (default; `--payload` selects `diag2-readonly` or the historical `fb-diag`), accepted only with the SHA-256 in [diag/manifest.json](../baremetal/diag/manifest.json), read from `Downloads\bare-metal-diag2.zip`.
2. **Restore** — as before, plus (tool version 2) a **post-run read-only raw check** of the boot region, closing the gap noted in the first test.
3. **Check**.
4. **Collect** — creates a private Python environment with pinned OpenCV/zxing-cpp once, decodes the media folder, compares with the expectation and writes `Downloads\ATM7039S-diag2-results-<time>.zip` (sanitized logs, verified capture, decode/comparison reports, observation record, build identity; media only with `--include-media`).

## 9. Physical experiment design

Sequence and stop conditions: [operator guide](../baremetal/diag/README.md). Duration: the emulated full run executes about 716 million instructions (synthetic scenario; counted with a block hook) besides about 3 minutes of timed display (checkpoint A once, three final cycles of three 7 s pages plus ~0.9 s per QR frame, a 10 s countdown). With caches off the physical instruction rate is unknown (an assumed 5–20 million/s gives 0.6–2.4 minutes), so the guide states 4–8 minutes as an estimate and uses a 5-minute unchanged-screen stall rule. Observable power-off criteria: [power report](power-management-shutdown.md) §6. Recovery: power report §7. One session collects every approved measurement; the readonly image is a reserve if the owner declines PMIC writes or if `full` fails before its PMIC stage.

## 10. Offline verification

| Check | Tool | Kind |
|---|---|---|
| Inventory generated = committed; ids unique; every evidence key resolves; excluded addresses never measured; termination rows exact | `tests/test_baremetal_diag.py` | static |
| Build: vendored files pinned; ELF/entry/segments inside owned ranges; no undefined symbols; no FP/SIMD, SVC/SMC/HVC, Monitor switch; the only coprocessor write is VBAR in `vbar_write`; every MRC is a generated stub or a fault-handler DFSR/DFAR read; readonly has no `i2c_write32` call; legacy header and CRCs; identity = committed manifest with clang 18 | `baremetal/diag/build.py` | static |
| Negative controls: injected SCTLR write, stray MRC, VFP instruction, I2C call in readonly → build rejected; a row removed from the allowlist → emulator violation | tests | harness |
| Isolated execution, synthetic scenario: no violation; every row recorded; entry registers preserved; VBAR captured before replacement; repeated timer samples advance; DTB exported and parsed; ends in power-off after exactly the three allowlisted RMW writes, SADDR first | `emulate.py` + tests | emulated payload |
| Fault injection: data aborts on two MMIO rows and undefined SCR/MVBAR → recorded, capture continues; invalid DTB pointer → `invalid`, kinfo skipped; PMIC identity mismatch, ONOFF wake disabled, NACK on step 2, PMIC ignoring power-down → no write / stop before EN_S1 / exactly one attempt | tests | emulated payload |
| Font rendering = font table (pixel-exact); console state screens | tests, `--snapshots` | emulated payload |
| Optical round trip: emulated screens → JPEG → decoder → byte-identical capture; with 2× scaling, perspective, blur, glare and noise; from an MJPEG video; incomplete recording names missing frames; corrupt/mixed frames rejected | tests | host tooling |
| Original U-Boot acceptance of the diag-2 image and jump to `0x8000` (fresh checkpoint-I replay, declared overlay) | `handoff.py` | emulated original firmware |
| Expected capture under the PR #10 models | `handoff.py --write-expected` | emulated |

The emulator is not an ATM7039S model: device registers answer from the scenario, CP15 from the scenario (QEMU's values are never used), PMIC/I2C from a small model of the stock framing.

## 11. Expected capture and comparison method

**Review correction (2026-12-01):** the first expected capture (SHA-256 `c3e9c8b7…a25d`, kept in `format_history`) had three host-side defects: the isolated emulator did not restore the supplied banked registers; PMIC registers absent from the PR #10 model were labelled as model values although the emulator invented 0; and the continuation MMIO check subtracted cumulative address sets, which hides repeated and model-dispatched writes. Corrected host code restores the banks, marks those PMIC rows UNMODELLED, counts every continuation write event, and refuses to write an expectation that fails. Fresh firmware-backed replays of checkpoint I (Koriki v1.0 SD2, verified image `d5bd3007…`) then regenerated [expected-capture.json](../baremetal/diag/expected-capture.json) for the current build and [expected-capture-tested.json](../baremetal/diag/expected-capture-tested.json) for the physically tested build `d2-7433e5718b802`. Both pass with 0 guard violations. Every continuation write is console TX, the read-only SD2 model or the modelled MMC FIFO-to-RAM DMA; none requires review. 34 PMIC registers are unmodelled. Against the corrected tested-build expectation the physical capture gives 179 exact / 55 dynamic / 402 model-limitation / 26 unexpected (historically 196/55/385/26). The physical observations and capture bytes are unchanged.

[expected-capture.json](../baremetal/diag/expected-capture.json) is produced locally (`python baremetal/diag/handoff.py --firmware-dir DIR --write-expected`): the original U-Boot runs from a fresh checkpoint-I replay to the diag-2 entry under the PR #10 models; the resulting machine state (CPU incl. banked registers, CP15 values the model holds, DTB/kinfo/SRAM bytes, every MMIO word the model holds, the PMIC register file) becomes an emulator scenario; diag-2 runs against it. Each expected record carries its provenance; rows the model has no value for are marked **UNMODELLED** (no prediction). No firmware bytes are committed (the DTB is represented by its SHA-256 and parsed `/chosen` and `/memory`).

[compare.py](../baremetal/diag/compare.py) classifies every row as exact match, masked match (named field masks), expected dynamic variation (counters, ADCs, wake flags, key state, live status), model limitation (UNMODELLED or a declared hypothesis), unsupported physical measurement (gate/profile/dependency), capture failure, unexpected discrepancy (with the affected areas: boot-chain reconstruction, DRAM init, clocks, Linux entry, DT, drivers, power management, bootloader) or unresolved. Models are not edited to agree with a physical value before the reason for a difference is understood.

## 12. Uncertainties the next session is designed to resolve

| Uncertainty (current status) | Rows |
|---|---|
| Physical handoff: R0–R2, mode/masks, SCTLR (MMU/caches/alignment), VBAR, TTBR0, ACTLR.SMP, CPACR (PR #10: emulated only) | `entry.*`, `cp15.*` |
| Secure vs Non-secure at handoff (unknown) | `cp15.scr`, `cp15.nsacr`, `gicd.igroupr*`, `scu.nsac` |
| CPU identity/revision for errata (Cortex-A9 assumed) | `cp15.midr`, `revidr`, `l2c.cache_id` |
| Final DTB after U-Boot fixups (emulated only) | `ram.dtb` |
| Real DRAM training results and final controller timing (training only emulated with response hypotheses) | `ddr.publ_*` (DQSTR/DQTR/GSR/ZQ), `ddr.upctl_*`, `ddr.dmm_*` |
| Clock tree, gates and resets at handoff | `cmu.*`, `sps.*` |
| GIC/IRQ quiescence, secondary CPUs off | `gicd.isenabler*/ispendr*/isactiver*`, `scu.power` |
| DMA/SD idle at the jump (Linux requirement) | `sd2.*`, `dma.ch*_start` |
| Display scanout registers (simple-framebuffer description) | `de.*`, `lcd.*` |
| Long-press restart cause; watchdog state | `pmic.sys_ctl2`, `pmic.sys_ctl1`, `wdt.*` |
| PMIC identity, regulator configuration readback (no voltage derived), charger/battery state | `pmic.*` |
| Loader structures surviving to the handoff | `ram.afi`, `ram.ini`, `ram.bootcode` |
| T0 timer rate (24 MHz firmware constant) | elapsed seconds on page 1 vs. video (displayed value wraps every ~179 s) |

Out of scope and unchanged: Linux bring-up, an independent bootloader, any clock/voltage/DRAM change, SD export, button input.
