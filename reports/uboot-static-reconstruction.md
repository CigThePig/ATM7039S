# Static U-Boot reconstruction

The five expanded reference images were rehashed against the acquisition manifest and extracted at disk `0x300000`. Each expanded image was verified independently, including Koriki and stock 230309 which deduplicate at the executable level. The older 1 GiB stock images are the complete pinned distribution members and preserve the truncated-GPT provenance described in the acquisition manifest. Container metadata and both CRC fields are recorded. [Acquisitions](../evidence/firmware/acquisitions.json) · [Static evidence](../evidence/firmware/uboot-static-analysis.json)

The static field `sector_rounded_load_end` records minimum align-up of the container. A subsequent continuous replay observed an extra sector in the real loader request, reducing the unknown portion of the padded FDT copy by 512 bytes for both families. [Live transfer measurement and provenance](uboot-pre-relocation-reconstruction.md#control-fdt-and-the-extra-loaded-sector)

## Release coverage

| Pinned release | Container SHA-256 prefix | Payload SHA-256 prefix | ELF32 Rel count | Bytes after nominal copy end read by the 8-byte loop | Control FDT SHA-256 prefix |
|---|---|---|---:|---:|---|
| stock-221203 | `d0fa625a9d08` | `64c1f45fe80f` | 6,596 | 4 | `49beef804c2a` |
| stock-221223 | `d50a93a02ec1` | `abafdff1c280` | 6,596 | 4 | `49beef804c2a` |
| stock-230309 | `814ce6dbe7ab` | `e0fdd70d5e6f` | 6,602 | 0 | `1258a8a8775a` |
| stock-20231014 | `5b8d5b2c99ba` | `f71fa81758d9` | 6,602 | 0 | `1258a8a8775a` |
| koriki-v1.0 | `814ce6dbe7ab` | `e0fdd70d5e6f` | 6,602 | 0 | `1258a8a8775a` |

| Family | Copy end / REL start / BSS start | REL end / control FDT start | BSS end | Early init / runtime init |
|---|---|---|---|---|
| 221203 / 221223 | `0x050a05cc` | `0x050ad3ec` | `0x050ea1c4` | `0x050890b0` / `0x05089140` |
| 230309 / 20231014 / Koriki | `0x050a0790` | `0x050ad5e0` | `0x050ea384` | `0x05089274` / `0x05089304` |

All have load/entry `0x05000000/0x05000040`, A32 little-endian code, 35 early initializers, 28 late slots, and the same checked GD/BD and reservation formulas. The early timer wrapper, CRT, AFI-RAM consumer and relocation loop are at the same linked entry addresses. Several other routine addresses moved with the March build, including the separate initcall dispatch and image/FDT setup functions. The JSON pairs corresponding routines by verified startup landmarks and init-table slots, and retains raw code and operand-aware fingerprints. A different fingerprint needs examination where internal data pointers or unpaired call targets moved.

The two December payloads differ at six bytes in their version string. The stock March and October payloads differ at 12 bytes. Nine of those are banner bytes and the other three change the instruction at `0x0501d9e4` from `mov r2, #0x1e0` to `movw r2, #0x1fb` in panel initialization. The March-family rebuild adds the GPIOC6 variant probe and `allenS500=1` bootargs path. The two control FDT families have the same Actions GS705A model and exposed MMC controller ordering. Each family has an identical relocation-table digest within it. Full component equality is only claimed where hashes match. [Historical board-variant and panel analysis](stock-boot-chain-reconstruction.md#8-cross-release-comparison-boot-020)

## Public source ancestry

All banners identify U-Boot 2015.04 and Actions-Semi. The closest inspected trees are upstream U-Boot tag v2015.04 (commit `f33cdaa4c3da4a8fd35aa2f9a3172f31cc887b35`) and the related Actions tree at `0a557e37a5274d40bcd357585d4bcd3b73619371`. The exact-file comparisons establish that the ARMv7 start, CRT, relocation loop, generic `board_f`, FDT placement/fixup and initcall sources are shared between these trees. The vendor runtime initialization differs. The direct copy, BSS, vector and reservation sequences in the binaries strongly match their architecture. The vendor AFI consumer, Owl naming and control tree are closer board-level references.

The related S500 config selects text base `0x08000040`; the shipped binary uses `0x05000040`. Its initial SP macro also differs from the observed target stack literal. The 32 MiB malloc plus environment allowance in the source explains the likely ancestry of the target's computed `0x2040000` constant. The amount is observed directly and the exact shipped preprocessor configuration remains unknown. The order, fields and footprint reported here came from the executables. No reconstruction of a vendor source tree is required to reproduce them. [Exact source files, revisions, hashes and file-level licensing](../specifications/uboot-static-source-references.json)

Community research identified the proprietary parts of the RG35XX boot chain and the use of related S500 materials. These findings complement the checked local pinned sources. [Tinyhack analysis](https://tinyhack.com/2023/12/31/reverse-engineering-rg35xx-stock-firmware/) · [KNULLI original RG35XX notes](https://knulli.org/pl/devices/anbernic/rg35xx/)

## Reproduction

Install `requirements-dev.txt` and `requirements-firmware.txt`. Prepare five expanded images using the pinned archive names and existing acquisition tool. A RAR-capable 7-Zip is needed for this exact reproduction. The upstream standalone 7-Zip 25.01 `7zz` extracted the three RAR members in this run.

```sh
python tools/acquire_firmware.py koriki-v1.0-release FW --expand
python tools/acquire_firmware.py anbernic-stock-archive FW --filename RG35XX-221203.zip --expand
python tools/acquire_firmware.py anbernic-stock-archive FW --filename RG35XX-EN-221223.rar --expand
python tools/acquire_firmware.py anbernic-stock-archive FW --filename RG35XX-64GB230309EN.rar --expand
python tools/acquire_firmware.py anbernic-stock-archive FW --filename RG35XX-20231014-EN4GB.rar --expand
python tools/uboot_analysis.py evidence FW
python tools/uboot_analysis.py check FW
```

To verify source bytes, save the files from the exact revision and path in each pin, beneath `SRC/<folder>/<path>`. Run `python tools/uboot_analysis.py sources SRC`. For historical suites also fetch the files from `tools/fetch_sources.py SRC` and the five `specifications/bootloader-source-references.json` entries in their historical folder names. The independent instruction controls invoke individual reservation routines under Unicorn with synthetic registers and inputs. Layout detection and evidence generation use Capstone 5.0.6 and static parsing.

```sh
ATM_FIRMWARE_DIR=FW ATM_SOURCES_DIR=SRC python -m unittest tests.test_uboot_analysis -v
python -m unittest discover -s tests -v
python tools/research.py validate
python tools/research.py generate --check
python tools/render_catalogue.py
python tools/render_html.py
```

The evidence covers linked ranges, load and disk coordinates, selected code/literal anchors, init orders, local call graphs, field accesses, relocation bounds, LMB and dependency landmarks. Exact global text/rodata/data/linker-list boundaries, function-pointer resolutions inside several peripheral routines, live runtime metadata and physical placement are open. [Runtime reference](../docs/uboot-runtime-reference.md) · [Execution handoff](pr10-research-progress.md)
