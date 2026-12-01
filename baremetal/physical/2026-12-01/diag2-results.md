# diag-2 physical closeout — 2026-12-01

**PASS on one original ATM7039S RG35XX: execution, acquisition, optical transfer, operator-observed automatic shutdown and normal Koriki reboot after restoration.** No new experiment is authorized by this report.

## Provenance and publication

- Tested revision: `dd14f9981f470609bd30af4eef562f5abfc003f3`; build `d2-7433e5718b802`, inventory tag `b1762eb2`, profile full.
- Image SHA-256: `6c0ffd94d184a08ae4f371bbdff78cf281ea43634fa070bdab00a8f76af2865f`.
- Operator's original ZIP: `ATM7039S-diag2-results-20261201-043921.zip`, SHA-256 `54c4a176100aa875ff7e6cca50ac56a95e7fcaf670bc17a2137d04162848cfa2`. Archive CRC check passed.
- Final raw capture: 39,052 bytes, SHA-256 `03f683c6528e67f447c0a4ec1aa1e7d4624e443e4ddb47e2dbfb25bdeaebb1cb`; capture ID `55db8f55`. Independently checked against collect report. Optical manifest hash is a distinct protocol integrity value, not the full raw file hash.
- With explicit owner approval under the revised publication policy, the [complete original binary capture](raw/capture.bin) and all five exact extracted memory regions are public. Their Git blob identities were independently matched against the operator-supplied ZIP. The ZIP itself remains owner-held, and the video was not supplied. The captures include vendor-derived structures; their third-party licensing status is not established and no new license is asserted. They are narrowly scoped research observations, not a firmware distribution. The first experiment's photograph has SHA-256 `8417db5d3a9130510f16e3bf281aed7ade76a02f42bd583f92afd6f3b4122921` and remains owner-held.
- Public artifacts: [all 667 observed record values](diag2-register-values.txt) (662 indexed initial readings plus five repeat samples; C2 entries are lengths, not memory bytes); [prepare](diag2-prepare.json), [restore](diag2-restore.json), [optical decode report](diag2-decode-report.json), [discrepancy register](diag2-discrepancies.tsv). Values correspond to the reviewed `baremetal/diag/measurements.json` inventory at the tested revision; all status=ok. Scalar export SHA-256 `3f054eb0d249cadd0938aeed43b7d8558a4a90b2191efe3f440b174e20915070`, independently matched by Git blob SHA `47d045b073c9457ccca31ebd2b3f17b8c9d8812d`. The public logs are normalized JSON, not byte-identical originals.

## Physical observation

Operator reported the run worked flawlessly and confirmed: "The handheld automatically powered itself off at the end of the test, remained off, and subsequently boots Koriki normally after restoration." This is an operator report, not an instrumented PMIC rail measurement; exact elapsed time, battery level, USB/TF2 status, board revision, screen-dark interval and video timestamps are not recorded. The ZIP's observation form was blank; this later statement is the shutdown attestation. Export precedes the power-down operation, so the capture alone cannot prove shutdown.

The decoder reports checkpoint A 34/34 and final 40/40 QR frames, 1,318 decoded symbols, zero rejected, no missing frames. Final capture contains 667 successful records (including five blob descriptors and repeated samples), inventory match, complete/timer-verified/PMIC-attempted/PMIC-identity-ok/vectors-installed/FDT-valid/checkpoint-A-reached flags. This confirms optical transfer on the tested display and phone, not all cameras.

## Card integrity

Prepare at 04:01:32 EST, restore at 04:38:37 EST, collect at 04:39:21 EST. All 21 recorded checks passed (5 original files + 3 raw before, 5 diagnostic files before restoration + 5 files after + 3 raw after). Original kernel SHA-256 `1b792401ae06904c85441a07f7e3b7fe32e80aef2a85211ef529fefee461f174` restored. Matching checked hashes and partition geometry; no full card/filesystem scan. Original log SHA-256 values: prepare `16b943d370253b1a61e70ad2d7999ed36a134bf9ffd90e3fffe69df0de84dbd7`; restore `c7e059b447cfad3a2d26c1cb9ed4377e13c07b3d03b6db3de0221aea20e90db5`; decode report `245ec7194d2d5282a040d5e3d8367b51df3b01448f8c67b19f6fe11fb91e0c36`.

## Comparison against the existing model

The supplied comparator classified 662 inventory rows: 196 exact, 55 expected-dynamic, 385 model-limitation, 26 unexpected (historical result, preserved). **Corrected after review:** against a fresh firmware-backed expectation for the tested build with corrected host code ([expected-capture-tested.json](../../diag/expected-capture-tested.json)), the same unchanged capture classifies as 179 exact, 55 expected-dynamic, 402 model-limitation, 26 unexpected. The 17 moved rows are PMIC registers the PR #10 model does not hold (SYS_CTL4/6/7/8, DC4/DC5 CTL0/1, LDO4/9/10, CHARGER_CTL2, FW_USE0–4); their expected zeros were invented, not predictions. The 26 differences are identical. The corrected expectation also predicts the banked FIQ/IRQ stack pointers (0x0debef4c, 0x0debff4c), which equal the physical values. These categories are not accuracy percentages. Five extra samples are included in the raw record count, not additional inventory rows. The 26 differences are five CMU, seven GPIO, nine DDR/DMM, three display and two I2C. Separately, two of five memory blob hashes differ.

- Entry R0–R12 match; R0=0, R1=0, R2=0x03800000, PC=0x8000, SP=0x0debe470, CPSR=0x600001d3, SCTLR=0x00c5087a, VBAR=0x0ff05000. These confirm the tested stock handoff, not all firmware families or Boot ROM entry.
- Display address 0x0fc00000, independently exercised by both payloads. Preserve scanout and reserve its memory for early Linux; actual Linux fbcon remains untested.
- PMIC SYS_CTL2=0x2680: bit 9 set and bits 8:7=01 (8 s reset). This strongly corroborates the earlier long-press restart. SYS_CTL0=0xe0cb, SYS_CTL1=0x004f, SYS_CTL3=0x4080, watchdog CTRL=0, reset status=0. The latter two are observations at capture time, not proof of all earlier states. The successful power-off is separately operator-attested. Do not generalize to other boards/charging conditions.
- Four sampled DMA channel start registers=0, SD2 state=0x00040ca8, sampled after entry. This supports quiescence of those channels at that point, not all DMA masters at the exact handoff.
- AFI byte-for-byte matches SD2 reference; INI and kinfo hashes match. DTB initrd bounds 0x02000000–0x023a43b1 match; actual bootargs additionally contain allenS500=1. Boot-code region hash differs. No claim about the cause until the differing bytes and live ownership are examined.
- Timer advances across samples; absolute frequency unmeasured. Final DDR training/register state is a snapshot, not historical training trace. No clock, voltage, DRAM timing or regulator changes were physically tested.

| Blob | Length | Physical SHA-256 | Model hash match |
|---|---:|---|---|
| [DTB](raw/ram-dtb.bin) | 28800 | a39c03520068d425069a376e62040b397b4b190d1645db75c23558b2dc9d2783 | no |
| [kinfo](raw/ram-kinfo.bin) | 904 | cc401ce5099578287fd15c062a92893754851bdb7ca3c1fe742bbff85e2281c2 | yes |
| [AFI](raw/ram-afi.bin) | 16 | ef803793a40d4eb8266f8c67f875b11df38e7682e316be408cef241276c23574 | yes |
| [INI](raw/ram-ini.bin) | 1024 | 4e9333fa11ac50ebdb725c454311e30b8798be03532358c476419ea297606247 | yes |
| [Boot-code](raw/ram-bootcode.bin) | 128 | 7da005abe5b1fcc17cb5306d7f3e46a74522d49404fa8218f24441637ff82f91 | no |

## Follow-up and merge boundary

The remaining mismatches are recorded, not silently tuned away. CMU gates/reset defaults, SD2 divisor, GPIO/pad state, DDR status/training/DMM, display control words and last I2C transaction need field-level evidence before model changes. Preserve measured inherited clocks and display for initial Linux, avoid claiming S500 driver equivalence, and verify timer/interrupt compatibility. An independent bootloader still needs earlier ROM/DRAM-init measurements; the final state does not establish safe writes. No additional physical test is required for the diag-2 milestone. Modern Linux is the next implementation milestone, not a result of this PR. Future host tooling must report progress (percent where measurable, elapsed time, current stage and periodic activity when total unknown).
