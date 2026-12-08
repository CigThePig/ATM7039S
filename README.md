# ATM7039S independent technical reference

A source-controlled research foundation for the Actions ATM7039S, using the **original 2022–2023 Anbernic RG35XX** as the board reference. Newer H700-based RG35XX models are outside scope.

**Status: research edition 0.3, 2026-11-24 (adds Anbernic stock firmware analysis).** This is a partial manual backed by source evidence, not a complete silicon specification or tested operating-system port. The initial offline edition did not access hardware; the first owner-operated read-only V3 session is documented as [OBS-001](reports/v3-first-hardware-capture.md). **PR #8** reconciles the boot chain with it: the TF1 boot card is on the SD2 controller, reached through AFI boot device `0x22` and U-Boot's `emmcboot` ([report](reports/sd2-boot-path-reconciliation.md)), and adds the hardware-testing lab: double-click `ATM7039S-Lab.cmd` and follow [the quick start](device/V3-LAB-QUICKSTART.md). No firmware/library/manual binaries are redistributed. The repository was already public when this work began; its visibility was preserved.

## Start here

**PR #10 closeout (functional-first transition):** the foundational reverse-engineering phase is closed. Start with the [modern Linux bring-up readiness handoff](reports/modern-linux-bringup-readiness.md), the [implementation summary of the boot contract](docs/bootloader-initialization-contract.md#0-implementation-summary-pr-10-closeout), the [optimization opportunity register](docs/optimization-opportunities.md) and the [PR #10 closeout report](reports/pr10-closeout.md). Original U-Boot instructions now run continuously from checkpoint I to the first Linux instruction ([handoff evidence](evidence/firmware/uboot-linux-handoff.json)).

**PR #11 part 1 (bare-metal, physical execution successful):** a 228-byte independently written ARM payload that draws a test picture into the U-Boot framebuffer, loaded by the unmodified stock chain in place of `/uImage`. [Report](reports/bare-metal-first-payload.md) · [operator guide](baremetal/README.md). [Physical observation and card logs](baremetal/physical/2026-12-01/README.md): expected pattern displayed on one original RG35XX on 2026-12-01; long-press shutdown restarted the device. The follow-up diag-2 test established an operator-observed automatic power-off.

**PR #11 part 2 (diag-2, physical capture and shutdown successful):** a second-generation bare-metal hardware-interrogation runtime that captures 662 allowlisted measurements (CPU handoff state, final DTB, clocks, DRAM controller/PHY, GIC, display, storage/DMA, PMIC), exports them as verified QR frames and ends with the stock PMIC power-down sequence. The long-press restart is explained by the ATC2603C hardware long-press **reset** (default 8 s), confirmed as enabled with an 8 s threshold by the physical SYS_CTL2 reading. [Physical closeout and evidence](baremetal/physical/2026-12-01/diag2-results.md): 667 successful records, full optical export, automatic power-off and normal Koriki boot after restoration on one unit. 26 unexpected comparison differences are recorded for follow-up. [Report](reports/bare-metal-diagnostic-runtime.md) · [power research](reports/power-management-shutdown.md) · [operator guide](baremetal/diag/README.md).


**L0-BENCH Linux test bench:** one L0 Linux package with a 22-pad controller wiring survey, the Koriki selection rule and three read-only SD variants in a single boot. The results screen records the controller and SD observations together. [OBS-012](baremetal/physical/2026-12-07-linux-L0-bench/README.md) (2026-12-07): controller 17/17 PASS; SD read without SCR correct, post-SCR reads corrupted; restoration PASS. Earlier L0-GAMEPAD and TF1 trials: [OBS-010/011](baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md). [Package](linux/part3/bench/README.md) · [owner guide](baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md).

**Bare-metal test suite (offline-verified, not yet physically run; for pre-kernel questions):** one reviewed program holding several isolated tests (handoff, register capture by section, timer rates, button survey, two-boot DRAM retention), selected per session by a plan written into the image, with per-test results, crash isolation, optional QR checkpoints and an optional two-button menu. Consecutive sessions need no restore in between. [Report](reports/bare-metal-test-suite.md) · [operator guide](baremetal/suite/README.md).

- [Technical reference manual](docs/technical-reference.md): 30 scoped sections, known resources and explicit unknowns.
- [Research summary](reports/research-summary.md): answers to the project's ten technical questions and work not completed.
- [Source catalogue](evidence/catalogue.md) and [findings ledger](evidence/findings.md): exact revisions, paths, line ranges, hashes, confidence and limitations.
- [Coverage matrix](reports/coverage-matrix.md), [knowledge gaps](reports/knowledge-gaps.md) and [next investigations](reports/next-investigations.md).

Physical testing: [baseline firmware choice](reports/test-firmware-selection.md) (Koriki v1.0 on a spare card), [spare-card risk assessment](reports/spare-card-risk.md), [serial console evidence](docs/serial-console.md), [GPU dossier review](reports/gpu-dossier-review.md), [pre-registered predictions](evidence/predictions.json) and the [read-only capture procedure](device/README.md). See OBS-001 and PR #11's physical reports for completed sessions.

**PR #13 (runtime research):** use ordinary Windows ADB for reviewed Koriki observations and the existing V3 and optical evidence tools for analysis, and the [computational research workflow](adb_research/computational/README.md) for predictions checked before each handheld trial. Start with the [research procedure](adb_research/README.md), [measurement safety register](adb_research/safety-register.md) and [first Codex session](adb_research/physical-validation.md).

**New: [Anbernic stock firmware reverse engineering](reports/anbernic-stock-reverse-engineering.md)**: four hash-pinned stock releases, the raw-loader container and DRAM bring-up (`0xb01c0000`/`0xb01c8000`), Koriki/stock/GarlicOS lineage, the board-variant strap, and stock GPU/USB behaviour.

**New: [Stock DRAM timing reconstruction](reports/ddr-timing-reconstruction.md)**: every DDR3 register value the stock loader computes, reproduced by Unicorn emulation, z3 symbolic evaluation and a readable model, each traced to firmware call sites and `bootloader.ini` inputs; cold boot detects ranks and capacity from a second ini record.

**New: [Stock boot-chain reconstruction](reports/stock-boot-chain-reconstruction.md)**: every stage from loader block 0 to the Linux jump, traced at instruction level in all four stock releases and reproduced by `tools/boot_chain.py`. The kernel, RAM disk and device tree are FAT files that U-Boot `mmcboot` loads (`check_boot_flag` overrides `bootcmd=run ramboot`), with the Boot ROM boundary at SRAM service `0xb4060400`.

[Offline continuation engineering report](reports/offline-continuation.md): released firmware, AFI writer/consumers, CPU topology, CMU fields, graphics ABI and recorded build blockers.

## What is established

Manufacturer-origin evidence explicitly distinguishes ATM7039S from ATM7039. Public board artifacts and related source provide useful resource maps, but their compatibility strings do not prove silicon equivalence. The related S500 manual and mainline drivers are valuable comparison sources; target applicability must be demonstrated block by block.

This edition records:

| Research product | Scope |
|---|---|
| 51 DT resource tuples | Software declarations; includes shared/auxiliary resources |
| 72 candidate header base groups / 1,760 register symbols | Explicit ATM7039-labelled source definitions; ATM7039S applicability inferred |
| 9 changed DT nodes | Gist versus published 2100mAh GPU DTB |
| 26 matching numeric resource pairs | Against mainline S500; not 26 proven compatible peripherals |
| Full Koriki v1.0 image + V6C boot fix | Hash-identified boot components and selected nested-rootfs binaries; no firmware redistributed |
| Four Anbernic stock releases (221203–20231014) | GPT/partition inventories, loader container, DRAM register sequence, kernel/U-Boot lineage; mirror-sourced, no manufacturer checksum |

<!-- ledger-counts:start -->
Ledger counts, generated by `research.py generate`: **147 findings**, 26 contradictions, 44 sources, 87 hashed source files, 47 catalogued firmware components, 3552 hashed files from 4 Anbernic stock images, 16 pre-registered predictions and 3 hardware observation records. Counts measure evidence products, not silicon coverage.
<!-- ledger-counts:end -->

A manufacturer-branded **329-page S500 document** was found and catalogued, with an [inspection guide](reports/related-manual.md). It is not an ATM7039S manual. SGX544 research from reMESA was also located and attributed; its maintainer distinguishes research from a demonstrated independent SGX544 renderer.

## Deliverables

| Requested artifact | Maintained location |
|---|---|
| Technical manual | [docs/technical-reference.md](docs/technical-reference.md) |
| Machine-readable register map | [canonical JSON](registers/canonical/hardware.json), [schema](registers/schemas/hardware.schema.json), [generated reference](registers/generated/reference.md), [CSV](registers/generated/registers.csv), [candidate C constants](registers/generated/candidates.h) |
| Source/evidence database | [sources](evidence/sources.json), [files](evidence/files.json), [findings](evidence/findings.json), [contradictions](evidence/contradictions.json), [artifacts](evidence/artifacts.json) |
| Family compatibility analysis | [family matrix](comparisons/chip-family.md), [mainline comparison JSON](comparisons/rg35xx-vs-mainline-s500.json), [DT changes](comparisons/gist-vs-batocera-2100.md) |
| Boot-chain documentation | [boot and dependencies](docs/boot-chain.md) · [U-Boot startup and relocation](docs/uboot-runtime-reference.md) · [Continuous pre-relocation startup](reports/uboot-pre-relocation-reconstruction.md) · [Continuous relocation and runtime initialization](reports/uboot-relocation-reconstruction.md) |
| Linux compatibility report | [driver assessment](reports/linux-compatibility.md), [structured report](reports/linux-compatibility.json) |
| Reusable tools | [commands, installation and reproduction](tools/README.md) |
| Coverage/gaps | [coverage](reports/coverage-matrix.md), [gaps](reports/knowledge-gaps.md) |
| Hardware validation plan | [proposed tests; V3 observed separately](reports/hardware-validation-plan.md); [V3 readiness (PR #7)](reports/v3-hardware-validation-readiness.md); [first V3 capture](reports/v3-first-hardware-capture.md); [SD0/SD2 reconciliation](reports/sd2-boot-path-reconciliation.md); [SD2 pre-DRAM reconstruction (PR #9)](reports/sd2-predram-reconstruction.md), [pre-DRAM reference](docs/predram-initialization.md), [ADFU loopback reconstruction](reports/adfu-loopback-reconstruction.md), [SD2 DRAM caller comparison](reports/sd2-dram-reconstruction.md); [more from V3](reports/v3-additional-analysis.md); [session retrospective](reports/v3-session-retrospective.md); [next hardware research (proposal)](reports/next-hardware-research.md) |
| Continuation roadmap | [ranked tasks](reports/next-investigations.md) |

## Reproduce and validate

For research changes, use the tiered [validation workflow](docs/research-validation-workflow.md). Start with `python tools/validate_research.py quick` (no firmware, under a minute) and inspect any firmware plan with `--dry-run` first. The repository checks below remain the CI baseline. Agent instructions are in [AGENTS.md](AGENTS.md).

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python tools/research.py validate
python tools/research.py generate --check
python tools/render_catalogue.py
python tools/render_html.py
```

Open `site/index.html` for the local HTML edition. It is generated locally/through CI; no website is deployed. Machine-readable data accompanies the HTML. Mermaid diagrams render on GitHub; the standalone HTML preserves diagram source and surrounding explanatory tables.

The [validation report](reports/validation-results.md) records executed checks. Source acquisition is separate and opt-in: `python tools/fetch_sources.py /path/to/inputs`, followed by `python tools/audit_sources.py /path/to/inputs` and `python tools/build_dataset.py /path/to/inputs`. Acquired third-party inputs stay outside commits. See the tool guide for parser limitations and independent DTC reproduction.

## Reading confidence correctly

A **verified source observation** means a file or manufacturer statement actually contains the claimed information. It is not a hardware test. Related-chip definitions remain candidates even when multiple sources agree. Unknown access types, reset values, widths, package pins and electrical limits are left unknown. No percentage of the processor is claimed documented.

Do not run the generated constants against hardware. This phase authorizes offline research only; future hardware procedures require explicit approval. The owner's working GarlicOS card and failing factory card are excluded from experiments.

## Licensing and attribution

Original tools, documentation and arrangement use [MIT](LICENSE). This does not relicense referenced source, documentation or binaries. Read the [source audit](reports/licensing.md) before importing or redistributing anything.

This builds on work by macromorgan, Yohanes Nugroho/Tinyhack, rg35xx-cfw and KNULLI contributors, Actions, Imagination, upstream Linux contributors and Gama/reMESA. Contributions should preserve their provenance and distinguish existing knowledge from new analysis. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Unified boot-chain reconstruction

The offline tool joins live block-0, pre-DRAM, DDR and app.bin execution with bounded U-Boot routines and the selected boot files. The five pinned firmware images reach a reconstructed Linux entry under the reference models. [Architecture](docs/boot-chain-emulation.md) · [Research report](reports/unified-boot-chain-reconstruction.md)

## Independent bootloader initialization specification

The contract follows the stock initialization path from the modeled Boot ROM boundary to the Linux entry. It records which behaviors existing stages consume, which conditions need hardware evidence, and what each independent implementation profile would require. [Specification](docs/bootloader-initialization-contract.md) · [Operations and dependencies](docs/bootloader-operation-reference.md)
