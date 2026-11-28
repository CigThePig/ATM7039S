# Continuous U-Boot startup on the original RG35XX

The live `app.bin` transfer reaches U-Boot at `0x05000040`. The same Unicorn machine then runs the CPU setup, CRT, all 35 original early init calls and the eight relocation-preparation instructions. The reference runs cover SD0 and SD2 for all five pinned releases. Both stops are before the original relocation routine. [Structured evidence](../evidence/firmware/uboot-startup.json)

## Inputs and execution

Opening a release checks its expanded size and SHA-256 through the existing loader verification. Startup checks the uImage format, both CRCs and the payload and container identities. It checks every successful U-Boot ROM-service read for contiguous disk and destination coordinates and rehashes the live sector bytes at the transfer. Stock 230309 and Koriki share a container. Their full disk and predecessor identities remain distinct.

The opt-in harness subclasses the historical execution and loader classes. It validates the existing handoff envelope and keeps its CPU, SRAM, sparse RAM, AFI, INI, ROM read log and model objects. It only changes the code and peripheral observation policy at U-Boot entry. Firmware executes the dispatcher's table loads, `blx` and error tests. The observer checks the loaded slot, the taken target and the actual return for each call. Checkpoint identities bind the expanded image, scenario, predecessor, CPU registers, SRAM and sorted sparse DRAM pages, backing MMIO, modeled peripheral state and ordered execution. The deterministic replay uses the same loader services and firmware inputs.

| Release | Payload SHA-256 prefix | SD0 | SD2 | 128 and 512 MiB SD2 |
|---|---|---|---|---|
| stock-221203 | `64c1f45fe80f` | B | B | B / B |
| stock-221223 | `abafdff1c280` | B | B | B / B |
| stock-230309 | `e0fdd70d5e6f` | B | B | B / B |
| stock-20231014 | `f71fa81758d9` | B | B | B / B |
| koriki-v1.0 | `e0fdd70d5e6f` | B | B | Shared executable covered by stock 230309 |

Within each release the SD0 and SD2 U-Boot instruction schedules and MMIO traces match. The AFI device byte and inherited clock gate word differ. In these runs gate register `0xb01600a0` carries `0x1a` on SD0 and `0x8a` on SD2. The boot-medium difference is retained in the memory trace and checkpoint lineage. The December family schedules 66,142 instructions through B. The March family schedules 66,238. The December FDT's padded copy is 0x40 bytes shorter, placing the future FDT, stack cursor and SP 0x40 bytes higher. The serial banner distinguishes stock build dates, and stock 221223 has different sector padding from stock 221203 despite its identical embedded tree. Stock 230309 and Koriki match at the U-Boot instruction, MMIO and memory-trace level within each medium. They retain separate expanded-image and predecessor identities.

The 128 MiB single-rank and 512 MiB two-rank cases use the original loader on its existing synthetic geometry models. The separate 64 MiB case stops at the loader storage admission boundary when the first U-Boot chunk would land at `0x05000000`. The harness preserves the original request and never raises the modeled capacity.

## CPU, timer and serial

The reset vector branches through `0x05000300` and `0x05000350` to the mode selection at `0x05000304`. Reference runs inherit SVC and maintain IRQ and FIQ masking. The `teq … #0x1a` and conditional mode changes implement a separate HYP branch. The reference path never enters HYP, and a direct Unicorn CPSR write attempting to select HYP from SVC retained SVC. Actual HYP behavior remains open. VBAR becomes `0x05000040`. The SCTLR sequence clears SCTLR.V, then bits 0–2 before setting bit 1 and bits 11 and 12. Original CP15 TLB, instruction-cache and branch-predictor maintenance, CP15 barriers and the MIDR read all execute under Unicorn 2.1.4. Evidence records the available CP15 register readings before and after these instructions. MIDR and cache/TLB effects are emulator behavior.

The initial stack literal is `0x050ffff0`. Low-level entry assigns r9 to `0x050fff48`, calls the timer at `0x050003c8`, and enters the CRT at `0x050036b4`. Early timer initialization and initializer slot 7 both enable a gate and write the control, counter and reload words at `0xb0168008/10/0c`. Timer reads in the reset delay use the inherited 2,400-tick rule and advance the modeled GPIO clock. The clock and reset read-modify-writes sample the live register file at `0xb01600a4` and `0xb01600ac`. Peripheral statuses and the timer timebase remain synthetic.

The firmware sets GD flag `0x100`, selects the serial descriptor through the executable's own indirect call and initializes UART3 using the AFI UART, pad and baud getters. Its output loop checks TX-full bit 6 before a store and TX-completion bit 10 afterward. The UART3 status model returns `0x400` to those reads. In the missing/invalid-magic AFI controls, original defaults select the UART5 path. That path uses the same readiness assumption and an explicitly synthetic `MFP_CTL0` reset word at `0xb01b0040` before its executed read-modify-write. Unknown reads stop with their PC and address. No initializer, timer routine, serial function or console print is intercepted in the reference runs. The console text in evidence comes from actual UART data stores. [UART reference source index](../evidence/files.json)

## Global data, board data and reservations

CRT stores 42 zero words at `[0x050fff48, 0x050ffff0)` before `board_init_f`. The complete list of tracked field addresses and widths is available via `run --detail`. In particular, GD+0x04 receives init flags, +0x08 receives baud, +0x20 is set when the console is available, and +0x24/+0x28 carry the environment pointer/validity candidates. The first tree pointer goes to +0x4c and the padded-copy destination and size go to +0x50/+0x54. The field at +0x4c is then republished with the copied pointer. GD+0x58 is a jump-table candidate from static work. Bytes without a proved interpretation retain their raw values.

The RAM fallback comes after the executed AFI getter checks the three-character magic and reads bytes +0x0c–0x0f as a little-endian word. The load at `0x050042f8` feeds the threshold test at `0x05003f8c` and the selected-size store at `0x05003f94/98`. Usable top comes from base zero and the selected size. The tool compares intermediate cursor updates and final structure addresses to a checked reference using the observed AFI size, monitor extent and FDT totalsize. It evaluates 32-bit firmware results separately from bounds and ownership admission.

| Koriki, 256 MiB | Observed result |
|---|---:|
| Usable RAM top | `0x10000000` |
| TLB base, size | `0x0fff0000`, `0x4000` |
| Relocation destination, monitor extent | `0x0ff05000`, `0xea344` |
| Heap base, reserved size | `0x0dec5000`, `0x2040000` |
| Board data | `0x0dec4fb0` |
| Replacement GD | `0x0dec4f08` |
| Control FDT copy, length | `0x0debff68`, `0x4fa0` |
| IRQ/exception-stack cursor | `0x0debff50` |
| Future SP | `0x0debeb40` |
| Relocation delta | `0x0af04fc0` |

At slot 24 the firmware allocates and zero-fills 0x50 bytes of BD and publishes the pointer. Slot 30 writes BD+0x48 and +0x4c with bank base zero and the selected capacity. Slot 34 calculates the relocation delta and copies exactly 0xa8 bytes from the original GD. The tool checks actual read and write coverage as well as final contents. TLB, heap and future monitor are reserved intervals. Their reservations do not establish initialized bytes. The preexisting-BD control shows why the cold case works. Cold allocation places GD immediately below BD. A supplied BD bypasses that reservation and assembly still derives r9 from the supplied BD, which disagrees with the actual new allocation. The harness stops before a GD-relative read through the incorrect r9.

## Control FDT and the extra loaded sector

The static evidence's `sector_rounded_load_end` is the minimum alignment of the legacy header plus payload. All five original early loaders calculate `((payload_size + 511) >> 9) + 1` at `0xb4065c60/64/6c/b0`. The actual ROM-service read log confirms one more sector than minimum rounding for every pinned release. Whole-image verification covers those disk bytes. The uImage CRC covers only the payload. This distinction corrects the original interpretation of the static bounds while retaining the original evidence.

| Family | Actual loaded end | Padded FDT end | Beyond minimum rounding | Beyond actual transfer |
|---|---:|---:|---:|---:|
| December | `0x050b1600` | `0x050b234c` | `0xf4c` | `0xd4c` |
| March, October and Koriki | `0x050b1800` | `0x050b2580` | `0xf80` | `0xd80` |

The evidence separates CRC-covered tree bytes, sector padding, any overlapping earlier stores and unknown DRAM. Both family representatives copy their entire padded interval. Zero, nonzero and mixed controls seed only the unknown region after the actual transfer. They change the copied-padding digest while the tree hash, header checks, reservation results and scheduled instruction traces remain equal through B. No separate read from the copy's source padding is observed before B. Physical power-on bytes and later uses of the copied padding remain unknown.

The malformed magic control reaches an original nonzero init return, then the dispatcher and hang path. Small and overflowing totalsize values pass the firmware's limited header examination and meet the harness's bounds checks before padded reservation or copy. The `fdtcontroladdr` override is a synthetic compiled-environment edit after image verification. Original environment lookup selects the supplied address and the original code copies that tree. No override is installed on reference paths.

## Failure controls

| Input | Observed operation and boundary |
|---|---|
| Missing or wrong AFI magic | Original size getter returns zero. Firmware writes `0x1f000000` to GD. The 256 MiB harness rejects it. The 512 MiB model with missing AFI reaches B using 496 MiB. |
| AFI size `0x7fffff` | Firmware selects fallback. Capacity guard rejects it. |
| AFI size `0x800000` | Firmware accepts 8 MiB. The heap subtraction wraps to `0xfe6c5000`. Harness stops before BD is allocated. |
| AFI larger than inherited RAM | Firmware publishes the supplied size. Harness rejects it and retains the inherited capacity. |
| 96 MiB AFI in the 256 MiB model | The computed heap overlaps the source monitor. Harness stops after the subtraction and before BD initialization. |
| Injected nonzero callback | Slot 2 executes and returns zero. The control changes r0 to 7 before the original dispatcher tests it. The dispatcher returns −1 and firmware reaches the failure loop. |
| Unknown UART read | Withhold the UART3 status rule. The first affected read is identified at the executed serial output instruction. |
| UART stall | Keep bit 10 clear. The recorded recent PCs and last MMIO access show the TX-completion polling loop when the budget is exhausted. |
| Instruction budget | A separate 16-instruction bound stops in CPU startup. |
| Preexisting BD | Firmware reaches checkpoint A. Derived r9 then differs from the copied GD pointer and the guard stops at `0x050036fc`. |

## Checkpoints and replay

Checkpoint A is `board-init-f-return` at `0x050036e8` before SP changes. It carries old and copied GD, BD, AFI/INI observations, peripheral and CPU state, reservation results and the completed dispatch. Checkpoint B is `before-relocation-branch` at `0x05003708`. The intervening instructions set `sp=0x0debeb40`, `r9=0x0dec4f08`, `r0=0x0ff05000` and `lr=0x0ff086cc` in the Koriki 256 MiB example. The checkpoint stores monitor and REL-table bounds and hashes. The instruction trace ends with `0x05003704`. No instruction at the branch or relocation entry is executed.

Prepare the inputs using the [static reconstruction commands](uboot-static-reconstruction.md#reproduction).

```sh
python tools/uboot_startup.py list
python tools/uboot_startup.py --firmware-dir FW run koriki-v1.0 sd2-reference --detail
python tools/uboot_startup.py --firmware-dir FW run koriki-v1.0 sd2-reference --through board-init-f-return
python tools/uboot_startup.py --firmware-dir FW suite --group reference
python tools/uboot_startup.py --firmware-dir FW suite --group controls
python tools/uboot_startup.py --firmware-dir FW evidence
python tools/uboot_startup.py --firmware-dir FW check
ATM_FIRMWARE_DIR=FW python -m unittest tests.test_uboot_startup -v
```

Use `replay_checkpoint(FW, release, scenario, checkpoint, expected_sha256)` from `tools/uboot_startup.py` in a Python context manager. Take the expected SHA-256 from the selected scenario and checkpoint in the evidence. The helper reruns the verified full input, checks the checkpoint identity and yields the stopped live loader and the record. A subsequent relocation experiment can extend that loader's execution policy on the same machine while keeping the backing image open inside the context. The present executor enforces the pre-relocation stop. It does not serialize proprietary executable bytes or a portable Unicorn context.

The successful runs establish software causality under the declared models. OBS-001 still gives SD2 and kernel-visible memory evidence. Actual Boot ROM privilege, DRAM training, MMIO reset values, PMIC rails, UART electrical timing and CPU cache behavior remain unverified. Original relocation, BSS clear and post-relocation execution are subsequent work.
