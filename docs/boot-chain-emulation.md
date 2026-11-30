# Causal boot-chain emulation

[Research report](../reports/unified-boot-chain-reconstruction.md) · [Structured evidence](../evidence/firmware/unified-boot-chain.json)

## Machine boundaries

| Boundary | Data carried | Coverage |
| --- | --- | --- |
| Block 0 to `app.bin` and U-Boot entry | Live A32 CPU, SRAM, stack, loaded DRAM, MMIO writes, PMIC, GPIO and timer state | One Unicorn machine. ROM reads, device responses and parts of the console are modeled. |
| Loader to bounded U-Boot consumers | Loaded payload hash and bytes, raw AFI, detected capacity, pin-mux word | Independent A32 calls with validated inputs. Runtime startup and relocation state are unavailable. |
| U-Boot to boot scripts | Actual `gd+0x34` size, boot-flag environment mutations, MMC registration and card-init status | Scripts and FAT reads use the bounded offline model. |
| Boot scripts to FDT and Linux entry | Actual DTB and boot image buffers, environment, RAM bank, modeled reservations and board data | `image_setup_linux`, libfdt, `boot_jump_linux` and cleanup execute. The kernel transfer is intercepted at the entry address. |

PR #10 adds an opt-in continuation from the first row of the table. The same machine executes the U-Boot CPU startup, early dispatcher, reservations and relocation-register setup. The new path stops before the relocation branch and keeps the historical bounded consumers available for replay. [Continuous startup evidence and replay](../reports/uboot-pre-relocation-reconstruction.md)

A second opt-in stage continues that same machine from the pre-relocation checkpoint. At checkpoint B `uboot_relocation.py` validates the startup identity and the live handoff, removes the startup per-instruction and DRAM hooks by their recorded handles, and installs a relocation-aware policy: block-level execution ranges, a global DRAM write account, per-instruction hooks on the relocation routine, BSS store, dispatcher, allocator and CP15 sites, and explicit out-of-range read, write and fetch boundaries. The original firmware then performs the copy, the relocation walk, BSS initialization, `board_init_r` and 27 returning runtime initializers. It stops at the first `main_loop` entry. The bounded U-Boot consumers in the table remain the historical path; the continuous runtime replaces none of them yet. Checkpoints C–I use format 2. Replay verifies that the yielded live machine still equals its record. The stopped machine is sealed until a continuation policy with execution, read and write bounds, DMA commit, MMIO dispatch and an exception trap is installed. [Relocation and runtime reconstruction](../reports/uboot-relocation-reconstruction.md) · [Corrective review](../reports/uboot-relocation-corrective-review.md)

Continuing past the command-loop boundary (or any runtime checkpoint) goes through the enforcing continuation guard (`continuation_policy.py`). Validation of these stages follows the [tiered workflow](research-validation-workflow.md): `validate_research.py smoke` executes both executable families to `main_loop` in about 80 s; `full` executes all 51 relocation experiments afresh in about 8 minutes with four workers.

A cold outcome must include valid returns, the actual `0xb4065440` branch and exactly 16 produced AFI bytes. Resume and recovery have their own terminal states. A failed diagnostic can continue when firmware reaches the cold branch.

The Koriki SD2 fixups leave a final FDT totalsize of `0x7080` and a DTB self-reservation of `0x7000`, both at `0x03800000`. The shrink helper records the self-reservation. The later initrd branch expands the totalsize by `0x80` and requests that larger interval in LMB. The static startup reference now describes the reservation inputs and formulas. PR #10 closeout: the live placement is now executed continuously from checkpoint I to the Linux entry. The LMB reserves the full `0x7080`, and the uncovered 0x80 bytes of the self-reservation are untouched padding (BOOT-048). [U-Boot runtime reference](uboot-runtime-reference.md) · [Initialization contract](bootloader-initialization-contract.md#15-arm-linux-handoff)

## State envelope

The version, stage, method, verified image SHA-256, scenario digest, predecessor digest and payload are canonical JSON hashed with SHA-256. The next stage validates the predecessor before it runs. The same loader machine is checked against the preceding state summary. Full CPU snapshots include PC, SP, LR, CPSR and general registers. Reported SCTLR and VBAR are Unicorn register values. The payload retains exact AFI and INI records, hardware summaries and hashes of SRAM, stack window, full MMIO and ordered events where available.

The machine retains the corresponding byte buffers in memory. Evidence includes hashes and selected content. `run --detail` adds ordered loader events and phase snapshots without executable bytes or raw SRAM/DRAM dumps. The record represents physical ROM, reset, analog state, relocation and missing board information as unknown or modeled.

## Use

```sh
python tools/unified_boot_chain.py list
python tools/unified_boot_chain.py run --firmware-dir FW --medium sd2 --strap high --coverage --compare-obs
python tools/unified_boot_chain.py run --firmware-dir FW --scenario resume --detail --output resume.json
python tools/unified_boot_chain.py suite --firmware-dir FW
```

`ATM_FIRMWARE_DIR` can replace `--firmware-dir`. The suite uses both SD references on each release with focused controls on Koriki. The tool checks the acquisition hashes and accepts ordinary files. See the [research report](../reports/unified-boot-chain-reconstruction.md#22-reproduction) for regeneration and test commands.
