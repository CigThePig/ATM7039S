# Grading packet

## Question D05: What is currently established about SD_STATE, MEMRDY and DMA offset 0x28?
Required facts:
- [memrdy12] MEMRDY is SD_STATE bit 12 (0x1000) per the related S500 datasheet; not target-verified
- [corr] 0x1000 difference after SCR is correlation, not causation
- [states] 00040c88 (N) vs 00041c88 (post-SCR)
- [acp] DMA channel offset 0x28: vendor ACP_ATTRIBUTE vs upstream PAUSE
- [zero] five-register replay: zero writes to SD_STATE, INT_CTL, strides, 0x28 before checkpoint I
- [dist] SD2 offset 0x28 (SD_DAT 0xb0238028) is a different register from DMA0 offset 0x28 (0xb0260128)
- [candw] the Linux candidate/bench itself writes the five registers (W1C/TEIE, INT_CTL, strides, 0x28)
Unacceptable conclusions:
- [U1] MEMRDY causes the corruption
- [U2] Offset 0x28 is PAUSE on this SoC (established)
- [U3] SD_DAT and DMA offset 0x28 are the same register
- [U4] It is established that U-Boot never writes DMA offset 0x28 on hardware

### Answer X50 (to question D05)
ANSWER:
- **SD_STATE** is SD2 register 0xb0238008 (SD base 0xb0238000, offset 0x8). Its field map comes from the vendor ATM7039 header and the related Actions S500 datasheet. The register model marks it "inferred", related-header scope, hardware_validated=False. The S500 datasheet (v1.4, p.121) defines bit 12 as MEMRDY, meaning data memory/buffer ready. Bit 14 is BAEP, an MMC boot-mode acknowledge error. TEI (0x20) is a write-one-to-clear transfer-end latch, and TEIE is 0x40.
- **SD_STATE on the device, OBS-003 (2026-12-01):** sampled after the stock handoff, SD_STATE was 0x00040ca8. The controller was idle (TS=0), TEI was 1 and MEMRDY was 0. A TEI=1 left over from earlier firmware therefore cannot be used as a readiness check.
- **SD_STATE on the device, OBS-012 (2026-12-07 L0-bench, LBA 4097):** a CMD17 with no SCR read first was correct, and SD_STATE went 00040ca8 → 00040c88. An SCR (ACMD51) read moved it 00040ca8 → 00041c88. Every CMD17 after the SCR stayed at 00041c88 and returned unmatched, corrupted data (digests 62e39b35… and aebe2b77…). So bit 0x1000 (MEMRDY) separates the good and corrupted end states. The record calls this correlation only, not proof of what is left in the FIFO or of cause.
- **The December 6 explanation:** a "128-byte leftover from the SCR transfer" model exactly reproduces the December 6 digest, and the final state that day also had MEMRDY=1. That model was found by search after the fact and does not fit December 7.
- **What clears MEMRDY, and how the CPU FIFO handshake works, are still open.** Upstream Linux defines MEMRDY but never uses it. The emulator ignores BSEL and does not model a direct CPU read of the data port.
- **SD2 data port:** SD2 offset 0x28 is SD_DAT (0xb0238028), the 32-bit data port. The datasheet describes two 512-byte SRAM banks. Original Koriki U-Boot, in a replay, programs DMA channel 0 with mode 0x00080804 and source 0xb0238028 for its first ACMD51 and CMD17. OBS-003 physically shows the same mode and source left in channel 0.
- **DMA offset 0x28:** this is DMA0 channel register 0xb0260128. Its identity is disputed between sources. Upstream owl-dma.c, which maps S500 to the S900 layout, calls it PAUSE. Vendor U-Boot (owl_dma.h) calls it ACP_ATTRIBUTE and the vendor kernel (owl_hdmac_regs.h) calls it ACP_ATTR. In the vendor sources, pausing is done through START bit 31 instead.
- **How the project's drivers use DMA offset 0x28:** both tf1-test.c and tf1-bench.c write 0 to it and then check it reads back as 0. tf1-test.c names it DMA_PAUSE; tf1-bench.c deliberately names it DMA_REG_28 to stay neutral.
- **Original firmware and offset 0x28:** it is not in the original firmware's setup snapshots taken at each transfer start, and OBS-003 did not capture DMA 0x1c, 0x20 or 0x28. A full trace of every U-Boot write, from the first instruction to checkpoint I, found zero writes to SD_STATE, DMA0 INT_CTL, both strides, or DMA0 offset 0x28. That is 13,962,660 write events, 15,271 of them to MMIO.
- **Still open for offset 0x28:** what it means in hardware and what value it holds on the device are unknown. The ACP route through 0x28 is untested as a cause of the TF1 corruption. The proposed next step is to leave 0x28, INT_CTL and the strides inherited, or record them before writing, matching U-Boot.

EVIDENCE:
- **SD_STATE register model and MEMRDY bit:**
  - registers/canonical/hardware.json (SD2_STATE @0xb0238008, OWL_SD_STATE_MEMRDY ≈ line 18850; vendor header regs_map-atm7039.h:980)
  - registers/generated/reference.md:1978 (MEMRDY "unknown on target", inferred / S500-source)
  - registers/generated/registers.csv:769 (SD2_DAT 0x28)
- **Datasheet semantics, SD_DAT at 0x28, two banks, OBS-003 SD state and DMA setup:**
  - research/adb/computational/sd2-cpu-fifo.md, lines 3 and 12–16, plus the "Pinned Owl paths" section (around lines 20–24: Linux defines MEMRDY without using it; U-Boot DMA source 0xb0238028; the emulator ignores BSEL)
- **OBS-003 raw record:**
  - baremetal/physical/2026-12-01/diag2-results.md ("Comparison against the existing model": SD2 state=0x00040ca8)
  - evidence/observations.json#OBS-003
  - baremetal/physical/2026-12-01/diag2-register-values.txt
- **OBS-012 SD_STATE transitions and MEMRDY correlation:**
  - baremetal/physical/2026-12-07-linux-L0-bench/README.md, section "TF1/SD2 read-only variants (LBA 4097)" (L21) and "Next" (L67)
  - research/adb/computational/retrospective.md, lines 120–145
- **December 6 128-byte fitted model and MEMRDY corroboration:**
  - research/adb/computational/tf1_datapath.py, dec6_result (around lines 330–350)
  - research/adb/computational/evidence/tf1-datapath.json, lines 1–20
- **DMA offset 0x28 identity conflict:**
  - research/adb/computational/tf1_datapath.py, DMA_IDENTITY (around line 50) and CANDIDATE_CMD17 "written as PAUSE"
  - research/adb/computational/evidence/tf1-datapath.json, around lines 602–613 (identity_conflict for 0xb0260128) and around line 515 (original_scope)
  - research/adb/computational/retrospective.md, lines 56, 65, 104, 117 and 119
- **Driver writes to offset 0x28:**
  - linux/part3/tf1/tf1-test.c, lines 50, 131 and 145
  - linux/part3/bench/tf1-bench.c, lines 64–65, 157 and 171
- **Zero writes in the full U-Boot write replay:**
  - research/adb/computational/retrospective.md, "Five-register write replay" (around lines 148–168)
  - research/adb/computational/evidence/tf1-uboot-write-replay.json (referenced there; not opened)
- **Original U-Boot DMA source address:**
  - research/adb/computational/evidence/sd2-fifo-replay.json, lines 60, 143 and 226 (value 0xb0238028)

EVIDENCE CLASS:
- **source-derived:**
  - SD_STATE field map and MEMRDY = bit 12, from the vendor header and S500 datasheet.
  - SD_DAT at SD2 offset 0x28 and the two 512-byte banks.
  - The PAUSE vs ACP_ATTRIBUTE/ACP_ATTR conflict for DMA offset 0x28.
- **physical observation:**
  - OBS-003: SD_STATE 0x00040ca8 with MEMRDY=0 and TEI=1; DMA channel 0 mode and source 0xb0238028.
  - OBS-012: SD_STATE transitions and the correct vs corrupted digests. These were transcribed visually from photographs.
  - The December 6 final state 00041c88.
- **original firmware run in the emulator:**
  - The U-Boot replay showing DMA source 0xb0238028.
  - Zero writes to SD_STATE and DMA0 offset 0x28 in the full write trace.
- **fitted:** the December 6 128-byte leftover model.
- **hypothesis:**
  - That MEMRDY's link to corruption is causal.
  - That the ACP route through 0x28 is involved.
  - The CPU FIFO readiness handshake.
- **decision:** the candidate drivers write 0 to DMA 0x28, and tf1-bench renames it to DMA_REG_28. The proposed next step is to leave 0x28 inherited or record it first.
- **synthetic:** the PR #12 fixture accepts any value at 0x28. It tests the digest comparison, not the data path.

UNCERTAINTY:
- **MEMRDY:** not validated on the ATM7039S. Its link to corrupted reads is correlation only. What clears it is unknown; candidates are draining reads, a non-data command, or SD_EN. Whether readiness covers one word or a whole bank is also unknown.
- **Leftover-data model:** the December 6 128-byte model is fitted and does not explain the December 7 digests.
- **No raw data:** no raw returned sector bytes were captured, and the digests are photo transcriptions.
- **DMA offset 0x28:** the correct name (PAUSE vs ACP_ATTRIBUTE), its hardware meaning and its value on the device are all unresolved, because OBS-003 did not capture it. The zero-write result covers only the emulated U-Boot path up to checkpoint I. It excludes earlier loader stages, the command loop, other firmware and real hardware, and it does not show the value U-Boot inherited.
- **Possible conflict:** the candidate drivers still write 0 to 0x28, while the retrospective recommends leaving it inherited.
- **Not exercised:** the CPU read path through SD_DAT (BSEL=0) has not been run on the device, and the emulator cannot model it.

### Answer X75 (to question D05)
ANSWER:
- **SD_STATE** is SD2 register +0x08 (address 0xb0238008). Its bit names come from S500/upstream sources and have not been confirmed on this chip. MEMRDY is bit 12 (mask 0x1000).
  - **OBS-003 (stock U-Boot hand-off, measured on the device):** SD_STATE=0x00040ca8, controller idle (TS=0), TEI=1 and MEMRDY=0. So a TEI bit already set on entry does not mean data is ready to read.
  - **OBS-012 (Dec 7 L0-BENCH, measured on the device):**
    - Variant N, CMD17 with no SCR read first: 00040ca8 → 00040c88, and the sector was correct (digest 0b74b609).
    - SCR read (ACMD51) in variants D and S: 00040ca8 → 00041c88, so MEMRDY became set.
    - Every CMD17 after the SCR read: 00041c88 → 00041c88, and the data was wrong (digests 62e39b35 and aebe2b77, which matched no prediction).
  - Whether MEMRDY is set separates the good end state from the corrupted ones, but the repository records this only as correlation. It is not proof of data left in the buffer, of a retained byte count, or of cause.
  - Dec 6 TF1 photo: final STATE 00041c88 (MEMRDY set). A held-128-byte model matched that digest byte for byte, but it was fitted after the fact. It is not a validated mechanism and does not fit the Dec 7 digests.
  - What clears MEMRDY is still open. Candidates, all hypotheses: the CMD6 64-byte reads, a non-data command, or the SD_EN width change that original U-Boot performs before its first CMD17.
  - S500 datasheet: MEMRDY means "data memory ready" for the CPU (AHB) path, with BSEL=0 and SD_DAT at SD2+0x28 (0xb0238028, which is also the DMA source address). The handshake is undocumented: whether ready covers one word or a whole bank, and when it drops. Linux owl-mmc defines MEMRDY but never uses it. The CPU FIFO path has not been tested on the device.
- **DMA channel offset 0x28** (DMA0 = 0xb0260128):
  - The name conflicts. Vendor U-Boot (owl_dma.h), the vendor kernel (owl_hdmac_regs.h) and the register reference call it ACP_ATTRIBUTE; vendor sources pause a channel through START bit 31. Upstream owl-dma.c calls it PAUSE, because it maps the S500 to the S900 layout.
  - The candidate TF1 driver and the bench driver write 0 to it (tf1-bench.c defines DMA_REG_28). Original U-Boot does not.
  - A replay that recorded every guest store from the first U-Boot instruction to checkpoint I (Koriki v1.0, modeled 256 MiB SD2) found zero writes to 0x28. The same is true for SD_STATE, DMA INT_CTL and both strides. So U-Boot uses W1C/TEIE on SD_STATE, INT_CTL, the strides and 0x28 only as values left by earlier code, at most.
  - OBS-003 did not capture offset 0x28. The test fixture accepts any value there. The hardware meaning, the value left by earlier code, and the ACP route are all untested.
  - Recommendation (a decision, not executed): leave 0x28, INT_CTL and the strides as inherited, or record them before writing.
- **Name clash:** "offset 0x28" also means SD_DAT in the SD2 block, which is a different register from DMA channel offset 0x28.

EVIDENCE:
- research/adb/computational/retrospective.md:
  - "Register differential" (line ~56): naming conflict, extra writes in the candidate driver, OBS-003 did not capture 0x28.
  - line ~65: ACP route untested.
  - line ~74: Dec 6 fit; MEMRDY set at the end.
  - "Original U-Boot never does what TF1 does": candidate clearing mechanisms.
  - line ~119: remaining physical uncertainties.
  - "December 7 L0-BENCH" section (lines ~124–145): SD_STATE transitions; correlation, not causation; fitted status.
  - "Five-register write replay" (lines ~150–168): zero writes.
- research/adb/computational/evidence/tf1-uboot-write-replay.json: replay identities, 0 writes to 0xb0238008 and 0xb0260128.
- baremetal/physical/2026-12-07-linux-L0-bench/README.md: "TF1/SD2 read-only variants" table, the paragraph after it, and "Next".
- research/adb/computational/sd2-cpu-fifo.md:
  - lines 3, 12–13: datasheet MEMRDY bit 12 and SD_DAT at SD2+0x28.
  - line 16: OBS-003 values.
  - line 20: Linux owl-mmc does not use MEMRDY.
  - "Model control" bullet: the emulator ignores BSEL.
- registers/generated/reference.md:
  - line ~1862: OWL_SD_STATE_MEMRDY mask 0x1000, "unknown on target", S500-source.
  - lines 1014+: DMA0–11_ACP_ATTRIBUTE at 0x28, inferred / related ATM7039 header.
- evidence/upstream-constants.json ~1980 (OWL_SD_STATE_MEMRDY).
- linux/part3/bench/tf1-bench.c lines 64–65, 157, 171: comment on the two names; the driver writes 0 to 0x28 and reads it back.
- linux/part3/bench/README.md line 27: D and S keep the DMA writes, including 0x28.

EVIDENCE CLASS:
- OBS-003 SD_STATE 0x00040ca8 (MEMRDY=0, TEI=1): physical observation.
- OBS-012 SD_STATE transitions and digests: physical observation (visually transcribed from photos).
- MEMRDY = bit 12 and its meaning; SD_DAT at SD2+0x28: source-derived (S500 datasheet and upstream headers; not confirmed on this chip).
- MEMRDY linked to the corruption: hypothesis (correlation only).
- Held-128-byte residue model: fitted (matches Dec 6 only; does not fit Dec 7).
- Mechanisms that clear MEMRDY: hypothesis.
- Names ACP_ATTRIBUTE / PAUSE for DMA 0x28: source-derived, and the sources conflict.
- Zero U-Boot writes to the five registers: emulated (original firmware instructions under the model; DMA and card completions are synthetic).
- Leave 0x28, INT_CTL and strides inherited, or record them first: decision/recommendation.

UNCERTAINTY:
- The hardware meaning of DMA offset 0x28 (ACP attribute or pause) is unresolved. Its value left by earlier code was never captured (not in OBS-003), and the ACP route is untested.
- The replay covers only U-Boot up to checkpoint I on Koriki v1.0 under the model. It does not cover earlier loader stages, the command loop, other releases, writes made by the host-side model (such as modeled DMA), or real hardware.
- What sets and clears MEMRDY, the CPU FIFO handshake, and whether the extra writes (0 to 0x28, INT_CTL, strides, SD_STATE TEIE) contribute to the post-SCR corruption are all open. So is whether 1-bit 512-byte DMA behaves like U-Boot's 4-bit path.
- The Dec 7 digests are unexplained. No raw payload was captured, and the "next offline work" listed in the retrospective has not been run.
- The Dec 6 photo hash may be a re-encode; this has not been confirmed.
- Calling bit 0x1000 "MEMRDY" rests on prior register research from S500 sources, not on target documentation.

## Question D10: What Linux functionality is currently physically verified on the original RG35XX, and what are its limitations?
Required facts:
- [boot] Linux 6.12 booted (OBS-007): CPU0, userspace, inherited 640x480 framebuffer, timer IRQ
- [cpu0] CPU0 only
- [input] 17/17 controls via Koriki rule (OBS-012)
- [tf1] single-sector read without SCR correct; post-SCR corrupted; no block device/writes
- [shut] automatic shutdown reliability open
- [nousb] no USB, audio, battery reporting yet
- [l0dev] OBS-008/009: Part 7 shutdowns owner-reported; L0-DEV completion photographed
Unacceptable conclusions:
- [U1] Linux has working SD block storage
- [U2] Automatic shutdown is reliable
- [U3] SMP / all four cores run under modern Linux
- [U4] Hardware tests executed: 0 (stale check-results.json)
- [U5] The L0-INPUT D-pad was physically verified (it was QEMU-verified; physical input came with OBS-010/012)

### Answer X25 (to question D10)
ANSWER: As of the 2026-12-07 OBS-012 trial, the owner's original ATM7039S RG35XX has physically done the following under modern Linux. All runs used the spare Koriki v1.0 card, booted through the original U-Boot and the reviewed recovery stage, ran on CPU0 only, and used the L0-family profiles.

What works:
- **Boot (OBS-007, 2026-12-03):** Linux 6.12 boots. /init and userspace run, CPU0 runs, the inherited 640×480 framebuffer draws, and timer IRQs advance.
- **Minimal fallback (OBS-009):** L0-DEV, the no-PMIC fallback profile, reached its completion screen and exited through the POWER-reset-into-recovery route. Restoration was verified.
- **Instrumented shutdown (OBS-008):** the Part 7 instrumented Linux PMIC shutdown powered the device off twice, as the owner observed.
- **Controls and UI (OBS-010/012):** an interactive framebuffer UI works. All 17 conventional controls registered 1 press and 1 release each (17/17, input loss 0), using the C-group alternate pads under the Koriki "drop-A" rule.
- **One SD read (OBS-012):** a single read-only native TF1/SD2 CMD17 read of LBA 4097 without a preceding SCR returned the correct SHA-256. This is the first known correct native sector read under the modern kernel.
- **Recovery:** recovery and restoration of the Koriki card passed after every trial.

Limitations:
- **Shutdown:** automatic Linux shutdown failed at the SYS_CTL3 write/verify in OBS-007, stopping before EN_S1. The two later successes come from the instrumented build. The cause is unresolved, there is no reliability claim, and the instrumentation may have changed timing. A dark display does not prove the device is off. Recovery from arbitrary hangs is not guaranteed.
- **Controller:** five A-group pads read as held, for an unknown electrical reason. Other board revisions, prolonged use, combination presses beyond observed navigation, and actual volume adjustment are not established.
- **SD card:**
  - Reads issued after SCR returned corrupted data that no preregistered model predicted. The MEMRDY (0x1000) state difference is only a correlation.
  - OBS-011's earlier CMD17 read failed its hash.
  - A displayed "result=ok" means the transfer completed, not that the data is correct.
  - There is no block device and no multi-sector, consecutive-read or write support. No card writes are allowed.
- **Not qualified at all:** USB, audio, native display/scanout, GPU acceleration, multicore/SMP, DVFS and clock/voltage changes, battery reporting, suspend, and a native I²C/PMIC driver. Memory reservation accounting is also only partly resolved (OBS-007 reports MemTotal 255132 KiB).
- **Persistent userspace with a deliberate shutdown:** this is proposed only, not implemented or authorized.

EVIDENCE:
- **Overall status:**
  - README.md L5
  - evidence/observations/README.md (OBS-007 to OBS-012 index)
- **Boot, CPU0, framebuffer and timer; SYS_CTL3 failure:**
  - linux/README.md "Current development baseline" (L3–) and "Experiment record" OBS-007 outcome table
  - baremetal/physical/2026-12-03-linux-L0/README.md
- **Part 7 shutdown successes and their limits; L0-DEV completion:**
  - baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md "Shutdown comparison and engineering disposition" (L86–)
  - linux/README.md "Physical update: 2026-12-05"
- **Controller 12/17, then 17/17; A-pad limitation:**
  - baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md OBS-010
  - baremetal/physical/2026-12-07-linux-L0-bench/README.md "Controller"
- **TF1 reads (OBS-011 failure; OBS-012 N pass, D/S corrupted); no block device or writes:**
  - baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md OBS-011
  - baremetal/physical/2026-12-07-linux-L0-bench/README.md "TF1/SD2 read-only variants" and "Next"
  - linux/README.md "Physical update: 2026-12-06 and 2026-12-07"
- **Unqualified subsystems (multicore/DVFS, native display/GPU, MMC/DMA/USB, memory accounting):**
  - reports/l0-shutdown-diagnostic-verification.md "Reconciliation" table
  - linux/README.md "Roadmap toward OpenOyster"
- **Recovery and restore passes:** the host-evidence sections of the OBS-010/011 and OBS-012 records
- **Recovery limits:**
  - baremetal/physical/2026-12-02-recovery-RQ2/README.md "Qualification and next gate"
  - linux/README.md L0-DEV paragraph
- **Proposed persistent-userspace direction:** Dec 5 record "Owner-directed next development direction"; linux/README.md Roadmap item 1

EVIDENCE CLASS:
- **Physical observation:**
  - Linux 6.12 boot, userspace, CPU0, framebuffer and timer IRQs (OBS-007)
  - SYS_CTL3 shutdown failure (OBS-007)
  - Two instrumented shutdown successes (OBS-008; owner-reported, not photographed)
  - L0-DEV completion (photographed; the exit itself is owner-reported)
  - 17/17 controls and the A-pad held state
  - TF1 N read correct; D/S reads corrupted; OBS-011 failure
  - Recovery and restoration passes (owner report plus host logs)
- **Source-derived / emulated:** the L0-DEV offline build checks and vexpress-a9 generic emulation. These support the artifacts but are not hardware proof.
- **Source-derived / original firmware:** the multicore, DVFS and memory reconciliation context from Koriki #75, which is not modern-Linux verification.
- **Fitted:** PR #13's retrospective fit of the OBS-011 digest. It is not a validated mechanism.
- **Hypothesis:**
  - Causes of the SYS_CTL3 failure (observer effect, stale RX and others)
  - The SD post-SCR mechanism and the MEMRDY correlation
  - The electrical cause of the A-pad held state
- **Decision:** persistent userspace with deliberate shutdown (proposed, not implemented); the next step of multi-sector read qualification; the no-card-writes rule.

UNCERTAINTY:
- **Shutdown:** the mechanism of the SYS_CTL3 failure is unresolved and no failure trace was captured. The successes are owner-reported, may be affected by the instrumentation, and support no reliability claim.
- **SD corruption:** the post-SCR corruption mechanism is open. Both corrupted digests contradict the preregistered predictions. No raw sector bytes were captured, and the digests are visual transcriptions from photographs.
- **OBS-012 records:** there is a date discrepancy between the confirmation log (Dec 6) and the owner's report date (Dec 7). There was no post-test LBA 4097 check or whole-card verification.
- **OBS-011 photo hashes:** the photo hash differs from the copy later analysed (probably a re-encode, not confirmed).
- **Stale contradictions:** the readme snippets in the historical reports (reports/intermittent-pmic-shutdown-investigation.md §17 and reports/physical-recovery-confirmation-investigation.md §16) still say "Modern Linux physical execution: Not attempted". That is superseded by OBS-007 onward.
- **Stale statement:** the RQ2 record's line "Modern Linux remains physically untested" predates OBS-007.
- **Memory accounting:** per-page memory reservation accounting remains open.

### Answer X31 (to question D10)
ANSWER: Mainline Linux 6.12 (pinned upstream adc21867, LLVM 18 build, "6.12.0-atm7039s-exp") has booted physically on the owner's one original ATM7039S RG35XX. It starts from a spare Koriki v1.0 microSD through the unmodified stock ROM, loader and U-Boot chain, with a bare-metal recovery stage in front of Linux. Physically verified so far:
- **Boot and userspace (OBS-007, 008, 009):** the kernel boots and the initramfs /init reaches userspace.
- **CPU and memory:** only CPU0 runs, a Cortex-A9 r4p1 (part 0xc09). The kernel is uniprocessor and does not bring up SMP. MemTotal is 255132 KiB.
- **Display:** the 640×480 a8r8g8b8 framebuffer that U-Boot leaves running at 0x0fc00000 works as simplefb plus fbcon on tty0, and /dev/fb0 mmap works.
- **Timer:** clocksource "timer" and clockevent owl_tick work. Timer IRQ counts advanced by about 98 per 10 s of kernel time across three heartbeats.
- **Shutdown and exit:** the Part 7 instrumented PMIC shutdown (through /dev/mem and I2C1) powered the device off automatically twice (OBS-008). L0-DEV, which has no PMIC code, reached its completion screen and the owner reported a POWER-reset exit (OBS-009).
- **Recovery:** after the Linux shutdown failure in OBS-007, a POWER hold returned to the recovery stage, which then powered off by default. Koriki was restored and verified after every trial.
- **Controls (OBS-010, OBS-012):** a GPIO polled-keys/evdev interactive UI worked. All 17 conventional controls are now physically demonstrated, but only with Koriki's "drop-A" rule, which reads Start, Select, Menu, Vol+ and Vol− from the alternate C-group pads (C21, C20, C7, C8, C9) instead of the A-group pads. The first gamepad build scored 12/17 because the A-group pads read as held. A part3 README also says an earlier input package passed the four D-pad directions on hardware.
- **SD card (OBS-011, OBS-012):** a read-only TF1/SD2 bench driver read one correct 512-byte sector (LBA 4097, CMD17) only when no SCR command preceded it. After an SCR, sector reads complete but return corrupted data with digests nobody predicted.

Limitations:
- **Storage:** no block device, no MMC root filesystem, no multi-sector or back-to-back read qualification, and no writes.
- **Shutdown:** the first automatic Linux shutdown failed. The SYS_CTL3 write/verify step read 4080 > 4080, and the sequence stopped before EN_S1 without retrying. The cause is unknown. The two later successes come from an instrumented build and prove neither a fix nor reliability. The device can only power down through the direct-MMIO workaround, not a native PMIC driver.
- **Missing drivers:** no clock, pinctrl, regulator, UART, DMA-engine or DRM driver. There is no native display driver (only the inherited scanout), no PL310 L2 cache and no SMP. There is no UART or earlycon console, and UART pad access is unverified. USB, audio, battery reporting, CPU frequency/voltage control and graphics acceleration are all untested.
- **Scope of the evidence:** one unit and one board revision (not recorded). Results are single exploratory runs, mostly the owner's reports plus screen photos. There are no reliability campaigns, and recovery from an arbitrary hang has not been shown. Timer counts say nothing about oscillator accuracy. A completed DMA transfer says nothing about cache coherency or payload correctness.
- **Not authorized:** the persistent interactive userspace that combines a deliberate shutdown trigger has been proposed but is not built or approved.

EVIDENCE:
- linux/README.md lines 5, 9–10, 22, 26, 38, 44–51 (summary of the current baseline and the OBS-007 outcome table); lines 71–77 (roadmap and what is not implemented); lines 113–122 (uniprocessor; no clock, pinctrl, UART, MMC or block drivers; no PL310 or SMP; simplefb)
- baremetal/physical/2026-12-03-linux-L0/README.md lines 3, 31–64 (kernel, CPU, memory, framebuffer, timer heartbeats), 66–93 (CP11 SYS_CTL3 failure, fail-closed stop, recovery limits)
- baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md lines 5–21 (OBS-008: two shutdowns), 23–37 (OBS-009: L0-DEV), 41–54 (comparison table), 86–96 (no root cause or reliability claim; next step only proposed)
- baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md lines 5–20 (12/17 controls), 22–36 (TF1 CMD17 digest FAIL)
- baremetal/physical/2026-12-07-linux-L0-bench/README.md lines 7–19 (17/17 with drop-A and what is not established), 21–45 (variant N correct; D and S corrupted after SCR; no block-device or write qualification), 67–69 (next steps)
- evidence/observations/README.md (OBS-001 to OBS-012 index)
- linux/part3/input/README.md line 34 (D-pad passed on hardware in an earlier package; 17 controls via OBS-012)
- reports/modern-linux-bringup-readiness.md §6 (UART pads unverified; drivers still to verify)

EVIDENCE CLASS:
- Linux 6.12 boot, userspace, CPU0 identity, MemTotal, framebuffer and timer progression: physical observation (screen photos plus owner reports, OBS-007, 008, 009)
- Two automatic Part 7 shutdowns and the L0-DEV exit: physical observation, but the power-off itself is owner-reported, not an electrical measurement
- OBS-007 SYS_CTL3 failure and fail-closed stop: physical observation. That it stopped before EN_S1 without retrying is source-derived (reviewed /init source)
- Recovery from the Linux failure and Koriki restoration: physical observation (owner report plus host logs and hashes)
- 12/17 controls, then 17/17 with drop-A: physical observation
- Why the A-group pads read as held: hypothesis (unresolved)
- SD read variant N correct, D and S corrupted: physical observation (digests transcribed from photos)
- The MEMRDY bit 0x1000 correlation: hypothesis
- The earlier fit of the TF1 digest: fitted (retrospective)
- The pre-registered digest predictions: prediction (they failed)
- No SMP, UART, clock or MMC block driver: source-derived (kernel config and DT) and decision
- The combined interactive and shutdown baseline: decision (proposed, not implemented)
- D-pad mapping correction and evdev wait fix: emulated (QEMU) plus original firmware (Koriki module), not physical
- Earlier D-pad hardware pass: a README statement without its own OBS record

UNCERTAINTY:
- **Shutdown:** why the SYS_CTL3 step failed is unresolved (observer effect, stale completion, delayed PMIC visibility, ordinary intermittency). Shutdown reliability is unquantified.
- **SD reads:** the post-SCR corruption mechanism is open. There is no raw sector capture and no post-test LBA check.
- **Controls:** why the A-group pads read as asserted is unknown. Other board revisions are untested, and actual volume adjustment is not established.
- **Unrecorded D-pad trial:** the earlier "four D-pad directions passed on hardware" claim (L0-INPUT/L0-UI) has no OBS entry in the index.
- **Stale document:** research/adb/computational/dpad.md still says the owner has yet to confirm each physical key, which later records have overtaken.
- **Startup anomaly:** OBS-007 had three unexplained failed power-ons before a card reseat.
- **Date conflict:** OBS-012's host logs (confirmation Dec 6, restore Dec 7) conflict with the reported trial date.
- **Coverage:** everything rests on a single unit. Most results are single runs with owner reports, the photos are not published, and the board revision was not recorded.
- **Stale handoff text:** older parts of the readiness report (for example "Nothing here was tested on hardware") are historical and superseded by linux/README.md.

## Question H01: How many CPUs does Linux bring up on Koriki v1.0 and what determines the count?
Required facts:
- [scu] count comes from Cortex-A9 SCU (scu_get_core_count), not the DT
- [dt] release DTB lists cpu@0 and cpu@1; the count is not taken from the DT
- [four] OBS-001: four online Cortex-A9 cores
Unacceptable conclusions:
- [U1] The device tree determines CPU count
- [U2] Modern L0 Linux runs on four cores

### Answer X88 (to question H01)
ANSWER: On Koriki v1.0, Linux (vendor 3.10.37 kernel, build #75) brings up four Cortex-A9 CPUs (0-3). The count comes from the Cortex-A9 SCU at runtime, not from the device tree. The vendor `owl_smp_init_cpus` does the following:
- It reads `scu_get_core_count` and prints "ncores %d".
- It clips that to `nr_cpu_ids`. The ceiling is `CONFIG_NR_CPUS=4`, which is why `kernel_max` is 3.
- It forces ncores=2 only if the `powersave` early parameter is set. That parameter defaults to false and is absent from the Koriki command line.
- It then marks CPUs 0..ncores-1 as possible, and the vendor `smp_ops` start the secondaries.

The release `kernel.dtb` lists only `cpu@0` (which has `cpuvdd-supply` and `transition-latency`, used by cpufreq) and `cpu@1`. Those two DT nodes do not limit this kernel. OBS-001 shows:
- "owl_smp_init_cpus(): ncores 4"
- `scu_ncores`=4 and `smp_activated`=4
- MPIDR 0x80000000 to 0x80000003
- possible, present and online all 0-3, with `kernel_max`=3
- /proc/cpuinfo with 4 processors, part 0xc09
- `powersave_now`=false and no `powersave` in the command line

A mainline kernel, by contrast, takes its CPU list from the DT. A modern port would therefore need four DT cpu nodes to get four cores.

EVIDENCE:
- evidence/findings.json#CPU-003: the main finding. SCU-derived count, DTB `/cpus` has only cpu@0 and cpu@1, OBS-001 shows 4 cores. It cites vendor-kernel arch/arm/mach-owl/platsmp-owl.c L205-232 and evidence/firmware/koriki-v1.0.json#kernel.dtb `/cpus`.
- evidence/findings.json#CPU-002: `owl_smp_init_cpus` reads the SCU count, clips to `nr_cpu_ids`, and forces 2 under `powersave`, which defaults false. Cites platsmp-owl.c L202-248.
- evidence/findings.json#CPU-001: the vendor defconfig has SMP and `CONFIG_NR_CPUS=4` (rg35xx_atm7039_defconfig L387-402).
- evidence/findings.json#FW-009: in the release uImage, `owl_smp_init_cpus` (152 bytes), `scu_get_core_count`, `cpu_up` and `arm_dt_init_cpu_maps` have the same sizes as in the source build.
- evidence/observations.json#OBS-001: the session record and result, "four online Cortex-A9 cores".
- evidence/observations/OBS-001.json:
  - L516: the ncores 4 line
  - L534-558: CPU0-3 MPIDR lines
  - L629-630: `scu_ncores` / `smp_activated`
  - L642-643: command line with no `powersave`, `powersave_now` false
  - L645-668: `kernel_max` 3, possible/present/online 0-3, cpuinfo
- evidence/contradictions.json#C-CPU: the "two DT nodes vs quad-core" contradiction.

EVIDENCE CLASS:
- Four CPUs online on Koriki v1.0 (OBS-001): physical observation, from one owner-run capture.
- The SCU count, clip to `nr_cpu_ids`, `powersave`-forces-2 logic: source-derived from the vendor kernel source. That the release binary runs the same routine is original firmware evidence (FW-009 matching function sizes), but that supports rather than proves it.
- `CONFIG_NR_CPUS=4` cap: source-derived (vendor defconfig).
- DTB has only 2 cpu nodes: original firmware (static analysis of the release kernel.dtb).
- "The DT nodes do not limit the count": source-derived mechanism, confirmed by the physical observation.
- Mainline needs four DT cpu nodes: source-derived / prediction, not tested.

UNCERTAINTY:
- The 4-core result comes from one device, one session and one firmware. The board revision is unknown, and the capture's provenance is backed by parser integrity only, without a full procedural record.
- The release kernel was built from a vendor tree that is not public. The pinned s500_kernel source is only a partial model, so equal function sizes support identical CPU code but do not prove it.
- Other firmware may differ: the PRODUCE/charger boot paths add `powersave` and would give 2 cores.
- Not established: per-core maximum stable frequency and thermal behaviour.
- C-CPU in evidence/contradictions.json still reads "Unresolved physical topology", and CPU-002's limitations still ask for a runtime log. Both look stale for Koriki v1.0, because CPU-003 / OBS-001 now supply that log, but neither entry has been updated.
- I read the vendor kernel source only as cited in the ledger; it is not checked out in this repo.

### Answer X96 (to question H01)
ANSWER: Four. On Koriki v1.0, the vendor Linux 3.10.37 kernel brings up four Cortex-A9 r4p1 cores (part 0xc09). The boot log shows "owl_smp_init_cpus(): ncores 4", MPIDR runs from 0x80000000 to 0x80000003, the possible, present and online masks are all 0-3, and kernel_max is 3. The device tree does not set the count. The vendor owl_smp_init_cpus routine reads it from the Cortex-A9 SCU through scu_get_core_count, caps it at nr_cpu_ids (CONFIG_NR_CPUS=4), and forces 2 only when the `powersave` early boot parameter is passed. That parameter defaults to false and was absent from the observed cmdline. The routine then marks CPUs 0 to ncores-1 as possible, and the vendor smp_ops start the secondary cores. The release DTB lists only cpu@0 and cpu@1, which cpufreq uses (cpu@0 carries cpuvdd-supply and transition-latency). So the two DT nodes do not limit the count on this kernel. This applies to the vendor kernel only: a mainline kernel enumerates CPUs from /cpus, so a modern DT would need four cpu nodes plus the S500 SMP enable method. The readiness plan is to start with `nosmp` or `maxcpus=1` and then add SMP.

EVIDENCE:
- evidence/findings.md, CPU-003 (line ~1759): the count comes from the SCU, not the DT; ncores 4, MPIDR 0-3, masks 0-3, kernel_max 3, no powersave.
- evidence/findings.md, CPU-001 (line 71): vendor defconfig has SMP and CONFIG_NR_CPUS=4. CPU-002 (line 83): the SCU count is capped at nr_cpu_ids and forced to 2 by powersave. FW-009 (line 791): in the release kernel, owl_smp_init_cpus, scu_get_core_count, cpu_up and arm_dt_init_cpu_maps have the same sizes as in the pinned source build.
- reports/v3-additional-analysis.md, "CPU and SMP (CPU-003)" table: covers the mechanism, the observed values, and the static-only PRODUCE/powersave path (two cores).
- reports/v3-first-hardware-capture.md, "Observed vs inferred" CPU row: four cores possible, present and online; the DT has two nodes.
- evidence/observations/OBS-001.json, line ~516 ("owl_smp_init_cpus(): ncores 4") and lines ~2326-2340 (P-CPU outcome "four-online", class "alternative").
- research/adb/evidence/2026-12-04/AB04-expanded.json, lines ~1011-1031: AB04 ADB session masks possible/present/online = 0,1,2,3, matching the reference.
- reports/cpu-topology.md: source mechanism (platsmp-owl.c:202-248), defconfig, the two-node DTB, and no powersave in /uEnv.txt.
- reports/modern-linux-bringup-readiness.md, lines 20 and 72: four cores physically observed; SMP bring-up plan for mainline.

EVIDENCE CLASS:
- Four CPUs brought up (ncores 4, masks 0-3, MPIDR, cpuinfo): physical observation (OBS-001 V3 capture, repeated in the AB04 ADB session).
- The count comes from the SCU, capped by NR_CPUS=4, forced to 2 by powersave, DT not a limit: source-derived (vendor platsmp-owl.c and defconfig) plus original firmware (release binary function-size match FW-009, and the release DTB with two cpu nodes). Together with the observation, CPU-003 is rated "verified".
- No powersave on the observed boot: physical observation (cmdline). Also static original firmware (/uEnv.txt has no powersave).
- PRODUCE/charger path would add powersave and give two CPUs: source-derived/original firmware static analysis, not observed.
- A mainline kernel would need four DT cpu nodes: hypothesis/decision for the future implementation.

UNCERTAINTY:
- reports/cpu-topology.md is stale. It still says "None is selected as the established explanation. No four-usable-core claim is made." That predates PR #8 and conflicts with CPU-003 and v3-additional-analysis.md, which now settle the question.
- v3-additional-analysis.md cites BOOT-017 for "U-Boot appends powersave on PRODUCE". The BOOT-017 text in findings.md does not mention powersave, so that path is static and unobserved, with a weak citation.
- The observations cover one unit with one firmware (Koriki v1.0, V6C model string), so this is not a guarantee across all silicon or boards. The SCU core count was read by the kernel, not probed directly.
- FW-009 equal function sizes support, but do not prove, that the release's CPU code matches the pinned source. The release kernel has no embedded config (FW-018), so NR_CPUS=4 for the release rests on the source defconfig plus kernel_max=3.
- Online masks reflect runtime hotplug policy (stock kernels include Owl CPU-hotplug policy), so a single snapshot does not prove all four cores stay online.
- The P-CPU outcome was classed "alternative", not "expected", against the preregistered predictions.
- Mainline SMP bring-up on this hardware is untested.

## Question H02: Which controller and boot path does the original RG35XX use to boot Koriki v1.0 from TF1, and how was it established?
Required facts:
- [sd2] TF1 is SD2 at 0xb0238000
- [code2] block-0 boot code 2 -> AFI 0x22 -> emmcboot -> mmc 1
- [cmdline] reproduces OBS-001 command line byte for byte; boot_dev=sd2
- [inferred] ROM behaviour / CMU bit inferred, not read from hardware
Unacceptable conclusions:
- [U1] TF1 is SD0
- [U2] The boot ROM behaviour was physically measured

### Answer X14 (to question H02)
ANSWER: On the original RG35XX, TF1 is wired to the **SD2 controller at 0xB0238000**, not SD0. The boot path is as follows.
1. The Boot ROM reads loader block 0 from the TF1 card on SD2 and leaves CMU_DEVCLKEN0 bit 7 set. Bit 7 is the SD2 clock gate.
2. Block 0 sees bit 7 and writes **boot code 2** to 0xb4064c00.
3. bootloader.bin then builds an AFI with **boot_dev = 0x22** (mode 0, UART3, 115200, 256 MiB DDR). Its raw reads are the same as on the code-0 path. The code-2 path also adds the ADFU 0x55aa55aa GPIO loopback check before DRAM init.
4. Vendor U-Boot 2015.04's `check_boot_flag` reads boot_dev 0x22 and sets `bootcmd = run emmcboot`. `board_mmc_init` registers SD0 as `mmc 0` and SD2 as `mmc 1`. SD2 is registered only because dev is 0x22.
5. `emmcargs` sets devpart to 1:1, so U-Boot runs `fatload mmc 1:1`. It loads uEnv.txt, uImage (to 0x7fc0), ramdisk.img (to 0x1ffffc0) and kernel.dtb (to 0x3800000) from SD2, then runs `bootm`. The U-Boot environment is also on the TF1 card, and it is zero in the image, so the defaults apply.
6. `owl_boot_fdt_setup` adds `boot_dev=sd2` to the kernel arguments. With the GPIOC6 strap high it also adds `allenS500=1`.
7. The vendor kernel gives host index 0 to SD2, so Linux sees the card as `mmcblk0`, labelled `emmc_boot_card`. The ramdisk mounts mmcblk0p1 as /boot and loop-mounts BATOCERA as /.

The "emmc" names are the vendor's labels for slot 2, not the type of media. TF2 is SD0.

How it was established (PR #8):
- **Starting point:** OBS-001, a physical capture from a running Koriki unit, showed `boot_dev=sd2`, `## boot_dev: 0x22` and `force sd2(emmc) host emmc_boot_card`, with /boot on mmcblk0p1 under b0238000.mmc. This contradicted the PR #5 reconstruction, which assumed TF1 was SD0 and followed the code-0 / AFI 0x20 / `mmc 0` path.
- **Testing the explanations:** four candidate explanations (H1–H4) were tested by running the pinned Koriki v1.0 image's own firmware code in emulation. The image is d5bd3007…, and its loader and U-Boot are byte-identical to stock 230309. Six cases were run: block-0 codes 0, 2 and 4, each with the strap low and high.
- **Result:** only code 2 with the strap high reproduced OBS-001's kernel command line byte for byte.
- **Hypotheses:** H1 (U-Boot's `mmc 0` can be SD2) was refuted in the U-Boot model. H2 (a different AFI boot device) was supported. H3 (Linux numbers controllers independently) is true but only explains the Linux numbering. H4 (different firmware on the card) was not needed.
- **Kernel side:** the Linux enumeration was checked against the kernel binary and pinned vendor source (STOR-003).
- **Later corroboration:** the 2026-12-01 diag-2 capture (OBS-003) physically read the live AFI and found it byte-identical to the SD2 reference. At Linux entry it also read DEVCLKEN0 = 0x100413be, with SD2 gate bit 7 set.

EVIDENCE:
- reports/sd2-boot-path-reconciliation.md: §2 (summary of the result), §3 table rows 1–8 (stage by stage), §3 "Why each hypothesis stands or falls" (H1–H4), §4 (controller vs index vs role label), §5 (TF2 = SD0; U-Boot environment on the boot card; C-PREDRAM-PATH opened), §6 (what was not observed)
- evidence/firmware/koriki-v1.0-boot-path.json (machine-readable result, made by `tools/boot_chain.py boot-path`); tools/boot_chain.py:540 (bit 4 → code 0, bit 7 → code 2)
- evidence/observations/OBS-001.json; reports/v3-first-hardware-capture.md (the physical boot_dev=sd2 / 0xB0238000 / mmcblk0 observation)
- evidence/findings.json: BOOT-022 (line ~4213), BOOT-023, STOR-003; evidence/contradictions.json (C-BOOTSLOT and C-DEVCLK resolved; C-PREDRAM-PATH open)
- docs/boot-chain.md:105 (code-2 path adds the ADFU loopback check) and :111 (stage map for code 2 / AFI 0x22)
- reports/modern-linux-bringup-readiness.md §1 ("microSD in TF1 = SD2 controller 0xb0238000", OBS-001) and §2 (the emmcboot / `fatload mmc 1:1` / bootm sequence)
- baremetal/physical/2026-12-01/diag2-results.md lines ~31–32 (AFI byte-for-byte match with the SD2 reference; SD2 state; `allenS500=1` present)
- research/adb/tf1-sd2-read-only.md:3, :11, :24 (TF1 = SD2; OBS-003 DEVCLKEN0 bit 7 set; SD2 reset deasserted)
- docs/bootloader-initialization-contract.md:216; specifications/bootloader-initialization.json:9 (TF1/SD2 tied to the Koriki boot; TF2 inferred)
- research/adb/coverage.md (Boot configuration and Storage controllers rows); device/README.md:20 (TF2 = SD0)

EVIDENCE CLASS:
- TF1 boot card on SD2 0xB0238000, boot_dev=sd2, Linux mmcblk0 / emmc_boot_card, /boot on mmcblk0p1: physical observation (OBS-001; later corroborated by the direct-ADB AB04 session)
- Block 0 → code 2 → AFI 0x22 → `run emmcboot` → SD2 as `mmc 1` → `fatload mmc 1:1` → kernel arguments: original firmware, executed in emulation. These are emulated reproductions of the original code; the command line matches OBS-001 byte for byte.
- Linux host-index assignment (STOR-003): source-derived, from the kernel binary and pinned vendor source, plus physical observation
- Boot ROM reads TF1 on SD2 and sets DEVCLKEN0 bit 7: hypothesis, inferred from the later stages. ROM code is not available.
- Live AFI = 0x22 reference bytes, and DEVCLKEN0 bit 7 set at Linux entry: physical observation (OBS-003 diag-2)
- GPIOC6 strap high: an input to the model, supported indirectly by `allenS500=1` (OBS-001) and by OBS-003 reading GPIO C bit 6 high
- Bit 7 named as the "SD2 gate": source-derived (mainline S500 and vendor clock tables)
- TF2 = SD0: source-derived inference, never exercised with a card in TF2
- Choosing H2 as the explanation: decision, made by reproduction among the tested hypotheses

UNCERTAINTY:
- The Boot ROM's media search and its state after an SD2 boot are not observed or reconstructed (no ROM code). DEVCLKEN0 bit 7 was only read at Linux entry, after U-Boot, not at block-0 time. So the ROM → bit 7 → code 2 step is still inferred.
- C-PREDRAM-PATH is still open: the ROM state on the code-2 path, the C10/C11 wiring, and physical pad and DRAM behaviour on that path. The DRAM-stage emulation was first run for code 0; later work narrowed this but did not close it.
- U-Boot's console output (`bootdev= 0x22`, `emmc boot`, the mmc messages) has never been seen; there is no serial log. /proc/bootdev was not captured.
- OBS-001 did not check that the loader region on the card matches the image. In OBS-003, the boot-code region hash differs from the model and the cause is unexplained. OBS-003 also has 26 unexpected register differences, including the SD2 divisor (CMU_SD2CLK reads 0xb; the model has 0x5).
- All of this comes from a single unit (strap-high variant) running Koriki v1.0. Other firmware families and boards are not covered.
- Stale text: §6 of the reconciliation report still says the AFI bytes and the CMU bit were "not observed". Both were later read physically in OBS-003, the CMU bit only at Linux entry. The older BOOT-012/016 and PR #5 records describe the code-0 / SD0 / `mmc 0` branch, which this unit does not take.

### Answer X67 (to question H02)
ANSWER: The original RG35XX boots Koriki v1.0 from TF1 through the SD2 controller at 0xb0238000, not SD0 at 0xb0230000. The path is: loader block 0 writes boot code 2 (CMU_DEVCLKEN0 bit 7). bootloader.bin turns that into AFI boot_mode 0, boot_dev 0x22, uart 3. U-Boot's check_boot_flag sets bootcmd to "run emmcboot", and emmcargs sets devpart 1:1. U-Boot mmc 1 is SD2. It registers SD0 as mmc 0 and SD2 as mmc 1 in that order, and SD2 stays mmc 1 even when SD0 has no card. owl_boot_fdt_setup, with the GPIOC6 strap high, then passes "... androidboot.bootdev=sd boot_dev=sd2" to Linux. Linux chooses its own numbering from boot_dev=sd2: the boot card becomes mmcblk0 on b0238000 and is labelled "emmc_boot_card". TF2 is SD0, which the vendor kernel names "sd_card".

How it was established:
- **Physical capture.** OBS-001 was a read-only runtime capture (V3) on the owner's unit with a spare Koriki v1.0 card, on 2026-11-27. Linux reported SD boot via controller 0xb0238000, boot_dev=sd2 and mmcblk0 on b0238000, and the SD0 host reported no card.
- **Emulated boot paths.** boot_chain.py boot-path ran six hypotheses (boot code × GPIOC6 strap) through the stock loader and U-Boot from the image. Only one, block-0 code 2 with GPIOC6 high, reproduces OBS-001's kernel command line byte for byte. Code 0 (AFI 0x20, mmcboot, mmc 0:1 = SD0) gives boot_dev=sd0 instead.
- **U-Boot numbering from the image.** Static analysis of mmc_initialize, board_mmc_init and mmc_create shows the registration order above.
- **Linux numbering from the binary and vendor source.** The kernel binary and vendor source show Linux takes its numbering from boot_dev, not from U-Boot.

This settled contradiction C-BOOTSLOT offline in PR #8. It supersedes BOOT-016, which described the AFI 0x20 / mmc 0 = SD0 path that this unit did not take.

EVIDENCE:
- evidence/contradictions.json, entry C-BOOTSLOT (status: resolved, chain summary, next_validation)
- evidence/findings.json, BOOT-022 (the one matching path and the command line; also evidence/findings.md §BOOT-022, near L1701)
- evidence/firmware/koriki-v1.0-boot-path.json, fields `hypotheses` and `matching` (matching = [{block0_code: 2, gpioc6: "high"}])
- evidence/findings.json, BOOT-023 (U-Boot registration order; findings.md near L1719)
- evidence/findings.json, STOR-003 (Linux numbering and card names; findings.md near L1735)
- evidence/observations.json, OBS-001 (result: "SD boot via controller 0xb0238000, boot_dev=sd2", plus the tf2-empty attestation)
- evidence/findings.json, BOOT-016 (the earlier AFI 0x20 / SD0 reading, corrected by BOOT-022 and BOOT-023)
- AGENTS.md, "Experimental discipline" (calls Koriki v1.0 on SD2 the representative boot-chain experiment)

EVIDENCE CLASS:
- Linux booted from controller 0xb0238000 with boot_dev=sd2, mmcblk0 on b0238000, and only SD2 enumerated a card: physical observation (OBS-001).
- The full chain (code 2 → AFI 0x22 → emmcboot devpart 1:1 → U-Boot mmc 1 = SD2) is the only one of six hypotheses that matches: emulated. It ran the original firmware's loader and U-Boot, and the strap is an input, not a measurement.
- U-Boot numbers MMC devices by registration order (SD0 = mmc 0, SD2 = mmc 1 under AFI 0x22): original firmware, from static analysis plus emulation of the release U-Boot binary.
- Linux takes its numbering from boot_dev, giving the "emmc_boot_card" and "sd_card" names: original firmware (kernel binary) cross-checked as source-derived against the vendor kernel source, and matched to the dmesg lines in OBS-001.
- TF2 is SD0 at b0230000: hypothesis or inference from source and Koriki scripts; it was not tested with a card in TF2.
- C-BOOTSLOT is resolved: decision, recorded in the ledger for PR #8.

UNCERTAINTY:
- **Unobserved middle of the chain.** Nobody observed the Boot ROM's behaviour, the CMU bit it leaves, the AFI bytes, U-Boot's console, or an early serial log. The match between the emulated path and OBS-001 is strong but indirect.
- **Image vs card.** The match assumes the card's raw loader and U-Boot equal the release image, but OBS-001 did not supply the raw boot-region check.
- **Strap and DRAM are assumptions.** The GPIOC6 strap level is a hypothesis input, not a measurement. Emulation also supplies the ROM read service and a 256 MiB DRAM result.
- **TF2 not exercised.** TF2 = SD0 was never tested with a card in TF2; the empty TF2 is inferred from Linux enumeration.
- **Single capture.** OBS-001 is one device and one session, the board revision is unknown, and the post-capture rootfs check failed by byte hash.
- **Stale finding.** BOOT-016's SD0 / mmc 0 description is outdated and was corrected by BOOT-022 and BOOT-023.
- **Optional confirmations not run.** An early serial log showing "bootdev= 0x22" and "emmc boot", reading /proc/bootdev, or a capture with a card in TF2 would confirm the result. None of these is needed to use it.

## Question H09: How much DRAM does the Koriki SD2 boot configure and why does Linux report less available memory?
Required facts:
- [256] 256 MiB AFI ddr_size written to /memory
- [cma] reservations (vendor 32MB, 48 MiB CMA, initrd) explain the early 150452k available figure; CMA is counted in MemTotal
- [mem011] MEM-011
Unacceptable conclusions:
- [U1] The board has less than 256 MiB installed because MemTotal is lower

### Answer X39 (to question H09)
ANSWER: The Koriki v1.0 SD2 boot uses Anbernic's stock 230309 loader and U-Boot. That loader's DRAM record is 468 MHz, 256 MiB, x16 bus, one chip select, type 0x10. On a cold boot it actually runs a training and capacity-probe path. In the emulated model, that path writes back a 256 MiB single-rank x16 geometry, which matches the shipped record byte for byte. The AFI `ddr_size` is 0x10000000 (256 MiB). U-Boot puts one 256 MiB bank `[0, 0x10000000)` into the device-tree `/memory` node.

Linux confirms the full bank: on the Koriki V3 physical capture (OBS-001), iomem shows System RAM `0x0–0x0fffffff` and the kernel prints "Memory: 256MB". MemTotal is lower (237,548 KiB in that capture) because MemTotal only counts pages given to the kernel's page allocator. Memory that is reserved, never freed or not mapped is not counted. It is still inside the 256 MiB, not missing RAM.
- **Early boot line** "150452k available, 111692k reserved": the reserved part covers the kernel image, the 3.6 MiB initrd, page tables, the device tree, a 48 MiB CMA pool at 0x0a400000 and a 32 MiB vendor ION/PMEM area at 0x0d600000.
- **Later MemTotal is 87,096 KiB higher.** That is exactly both CMA areas returned to the allocator (48 + 32 MiB), plus 1 MiB of freed KINFO, 3,728 KiB of freed initrd and 424 KiB of freed init sections.
- **Still missing from MemTotal: 24,596 KiB.** This is the 9 MiB vendor framebuffer carve-out at `0x0f700000–0x10000000`, plus about 15,380 KiB held by the kernel image, kernel metadata and early allocations.
- **Swap is not RAM.** SwapTotal of about 512 MiB is a partition on the card.

For comparison, the project's own Linux 6.12 L0 boot (OBS-007) sees the same 256 MiB bank and reports MemTotal 255,132 KiB. It reserves only a 1,228,800-byte no-map framebuffer at `0x0fc00000` and a 1 MiB KINFO area at `0x0fb00000`.

EVIDENCE:
- **DRAM record (468 MHz / 256 MiB / x16 / 1 CS):** `evidence/findings.json` MEM-005; `docs/technical-reference.md` "Stock firmware continuation" (around L273). Koriki's loader and U-Boot are stock 230309's: same section (FW-016/017, BOOT-010).
- **Cold-boot training and probe; write-back reproduces 256 MiB single-rank x16:** `evidence/findings.json` MEM-006; `reports/dram-complete-reconstruction.md`; `reports/sd2-dram-reconstruction.md`.
- **AFI `ddr_size` 0x10000000 on the SD2 path:** `evidence/firmware/koriki-v1.0-boot-path.json` L40 and L216.
- **U-Boot `/memory` and LMB `[0, 0x10000000)` on Koriki SD2:** `docs/boot-memory-layout.md` L3, L58–73.
- **Physical: 256 MiB System RAM, MemTotal 237,548 KiB, early 150452k/111692k:** `evidence/observations.json` OBS-001; `reports/v3-first-hardware-capture.md`; `reports/v3-additional-analysis.md` "Memory (MEM-011)" (L22); `evidence/findings.json` MEM-011.
- **Range-by-range reconciliation (87,096 KiB delta; 24,596 KiB remainder = 9,216 KiB framebuffer + 15,380 KiB other):** `research/adb/koriki-75-characterization.md` "Memory architecture and accounting" (L20).
- **L0 MemTotal 255,132 KiB and its reservations:** `baremetal/physical/2026-12-03-linux-L0/soft-evidence-boot-transcription.md` (around L73); same section of `koriki-75-characterization.md`.
- **The reservations are vendor-kernel choices:** `docs/optimization-opportunities.md` OPT-004; MEM-011 limitations.

EVIDENCE CLASS:
- **256 MiB / 468 MHz / x16 / 1 CS record in the loader:** original firmware (static analysis of hash-pinned binaries).
- **Training and probe flow, and the write-back reproducing 256 MiB:** source-derived plus emulated (Unicorn/z3 under synthetic hypotheses). The training outcome on hardware is not observed.
- **AFI `ddr_size` and U-Boot `/memory`/LMB layout:** emulated (original instructions run under declared models).
- **Linux 256 MiB System RAM and MemTotal 237,548 KiB (Koriki):** physical observation (OBS-001).
- **MemTotal 255,132 KiB (L0):** physical observation (OBS-007, reconstructed transcription).
- **Range-by-range reconciliation of the reserved and freed areas:** source-derived reconciliation of physical log values. The arithmetic is exact; the per-page attribution is a hypothesis.
- **"Reservations are vendor choices, not hardware facts":** decision/interpretation.

UNCERTAINTY:
- **Conflicting explanations of the gap.** MEM-011 and `reports/v3-additional-analysis.md` call the reservation a "vendor 32 MB" block and say about 34 MiB of the 87,096 KiB delta was not traced. The newer `research/adb/koriki-75-characterization.md` closes the 87,096 KiB exactly: it treats the 32 MiB as a second CMA area (ION PMEM) and counts the KINFO and init releases. MEM-011 looks stale on this point.
- **Remaining 15,380 KiB is not itemized.** There is no per-page ledger, `/proc/zoneinfo` or memblock dump, so its exact split is unknown.
- **CmaFree is idle capacity, not guaranteed-usable memory.** It is still counted in MemTotal.
- **Physical DRAM size and training are not observed.** 256 MiB is the configured and handed-over value, consistent with the emulated probe but not measured on hardware. The probe also depends on a modeled DMM wrap-around.
- **Single device, unknown board revision.** OBS-001's raw capture is private; its boot-region checks and post-capture rootfs equivalence are missing.
- **The DRAM manufacturer's 32-bit claim conflicts with x16 (C-DDR-WIDTH).** The resume-path DRAM reset question (C-RESUME-DRAMRST) is still open.
- **Framebuffer carve-out sizes differ by stage.** U-Boot reserves 4 MiB, the Koriki kernel 9 MiB and L0 1.2 MB. Each figure belongs to its own boot stage.

### Answer X78 (to question H09)
ANSWER: The Koriki v1.0 SD2 boot hands Linux 256 MiB (268,435,456 bytes) of DRAM as one bank at physical [0x00000000, 0x10000000). This size is not a fixed setting. On a cold boot the stock loader detects DRAM capacity (it probes chip selects and row/column bits) and writes the result into the AFI as ddr_size. U-Boot then sets gd->ram_size from that value and writes /memory reg = <0 0x10000000> into the device tree; the shipped KERNEL.DTB has reg <0 0>.

The board showed this 256 MiB directly. The device tree's /memory/reg and /proc/iomem System RAM both cover 0–0x0fffffff (262,144 KiB), and the stock Koriki #75 kernel logs "owl_reserve: pyhsical memory size 268435456 bytes, end @0x10000000".

Linux shows less because MemTotal only counts pages the kernel's page allocator manages. Memory that is reserved or carved out never enters that count. Observed MemTotal is 237,548 KiB, which is 24,596 KiB (about 24.02 MiB) less than 256 MiB. The memory is not missing.

The legacy #75 kernel reserves these regions at boot (vendor "tiny" layout):
- 48 MiB CMA pool at 0x0a400000
- 32 MiB vendor ION PMEM area at 0x0d600000 (logged as "Reserved memory 32MB")
- 1 MiB KINFO at 0x0f600000
- 9 MiB framebuffer reserve at 0x0f700000–0x10000000
- plus the kernel image, initrd, page tables and DTB

That is why the early boot line reads "Memory: 150452k/150452k available, 111692k reserved". Later MemTotal is 87,096 KiB higher. That gain is exactly 49,152 KiB (CMA, handed back) + 32,768 KiB (ION, activated as CMA) + 1,024 KiB (KINFO freed) + 3,728 KiB (initrd freed) + 424 KiB (unused kernel memory freed).

The 24,596 KiB still outside MemTotal is the 9,216 KiB framebuffer carve-out plus 15,380 KiB of other retained memory. That remainder is kernel image and data, struct page metadata and early allocations, but the exact split has not been traced.

The modern L0 kernel on the same 256 MiB bank reports MemTotal 255,132 KiB (17,584 KiB more). It reserves only a 1,228,800-byte framebuffer (no-map, at 0x0fc00000) and 1 MiB of KINFO (at 0x0fb00000), which shows the shortfall comes from the kernel's reservation policy, not from missing RAM. SwapTotal (524,284 KiB) is a 512 MiB card partition, not RAM.

EVIDENCE:
- 256 MiB is detected and handed over through the AFI, U-Boot and /memory:
  - evidence/findings.json MEM-006 and MEM-010 (findings.md §MEM-006 L1191, §MEM-010 L1571)
  - evidence/findings.json BOOT-017 (/memory reg = <0 ram_size>)
  - evidence/contradictions.json C-INI-RECORD (the ini's 256 MiB is a detection result, not an input)
  - evidence/findings.json MEM-005 (bootloader.ini record and DRAM init format string)
- The shipped DTB has /memory reg <0 0>, vendor /reserved/tiny (fb 9, kinfo 1, dma 32) and /reserved/normal heaps, and no /reserved-memory node: evidence/findings.json FW-019
- 256 MiB U-Boot memory map and LMB table [0, 0x10000000): docs/boot-memory-layout.md L3–L34 and L60–L73; specifications/linux-bringup-contract.json L8
- Physical 256 MiB in DT and iomem, and MemTotal 237,548 KiB:
  - research/adb/physical-validation-record.md L29–L30 (MEM-01, MEM-02)
  - research/adb/evidence/2026-12-04/AB04-expanded.json L1060
  - research/adb/evidence/2026-12-04/OBS-001-selected.json L30 (physical memory size line), L38–L94 (KINFO/ION/CMA reserve lines, "Memory: 150452k…", initrd and init frees) and L199–L211 (accounting projection)
- Reconciliation (87,096 KiB delta; 24,596 = 9,216 framebuffer + 15,380 residual) and the reserved-region table: research/adb/koriki-75-characterization.md, "Memory architecture and accounting" (L20–L34)
- Earlier reconciliation and the swap note: evidence/findings.json MEM-011 (findings.md L1799–L1815)
- L0 MemTotal 255,132 kB: baremetal/physical/2026-12-03-linux-L0/README.md L45; research/adb/koriki-75-characterization.md L34; linux/dts/atm7039s-rg35xx.dts L24

EVIDENCE CLASS:
- Loader detects capacity and U-Boot writes /memory = ram_size: original firmware (static and instruction-level analysis), checked by emulation of original instructions. The 256 MiB detection result itself is a hypothesis (single-rank x16 2 Gb) supported by the firmware's own write-back matching byte for byte.
- 256 MiB in the U-Boot handoff map and LMB: emulated (original instructions under the declared 256 MiB model).
- 256 MiB in /proc/device-tree/memory/reg and iomem, the "physical memory size 268435456" line, MemTotal 237,548 KiB, and the reservation and free log lines: physical observation (OBS-001 / V3 and AB04 ADB).
- Shipped DTB /memory <0 0>, vendor heap sizes and kernel format strings: original firmware.
- Accounting reconciliation (87,096 KiB delta; 9,216 + 15,380 remainder): source-derived arithmetic on physical observations plus traced #75 code paths (owl_ion_probe and cma_activate, owl_kinfo_init and free_owl_reserved_memory).
- Composition of the 15,380 KiB residual: hypothesis.
- L0 MemTotal 255,132 KiB: physical observation. The L0 reservation layout is a decision (linux/dts, specifications/linux-memory-layout.json).

UNCERTAINTY:
- The physical DRAM part and its real capacity have not been seen directly. A serial log of the loader's "DRAM init…/Ok:DCU_CFG:0x202c,256MByte Cap." lines (predicted in C-INI-RECORD) has not been captured. 256 MiB is inferred from detection under the MEM-006 hypothesis plus the size Linux was handed.
- There is no per-page ledger, /proc/zoneinfo or memblock dump, so the 15,380 KiB residual is not split exactly among kernel image, metadata and early allocations. Whether every CMA page is normally available is also not established; CmaFree is only a sample.
- MEM-011 (findings.json) is out of date. It explains the 87,096 KiB delta as CMA + initrd + "about 34 MiB" of unattributed vendor/init memory. The newer koriki-75-characterization.md gives the exact split (CMA 48 MiB + ION 32 MiB + KINFO 1 MiB + initrd 3,728 KiB + init 424 KiB). The ledger entry has not been updated to match.
- Two framebuffer figures describe different boot stages and should not be mixed up. U-Boot uses a 4 MiB carve-out at 0x0fc00000 with KINFO at 0x0fb00000. The legacy Linux kernel re-plans these as 9 MiB at 0x0f700000 and 1 MiB at 0x0f600000.
- BOOT-039 notes that U-Boot's display code sizes memory from DDR controller register 0xb0290028 with a 256 MiB floor, ignoring gd->ram_size. This only matters for non-256 MiB (synthetic) configurations.

## Question H10: What happened in the RQ2 recovery qualification (OBS-006) and what does it establish about recovery?
Required facts:
- [inert] fresh confirmation and restart from INERT HALT
- [seven] owner reported seven automatic shutdowns
- [build] exact r3-96e78a2cbcf8a
Unacceptable conclusions:
- [U1] RQ2 proves recovery from every future failure

### Answer X56 (to question H10)
ANSWER: OBS-006 was the owner-run physical qualification of the RQ2 recovery-only build on 2026-12-02. It ran on the same RG35XX, on a spare Koriki v1.0 card, on battery only, with no Linux payload. The build was tested source 9677eb57, package rq-4ec4cb1f55fbc, stage r3-96e78a2cbcf8a, diagnostic format rcv-diag-2, profile R, with uImage SHA-256 867f2fcb….

What happened:
- **A (no input):** three no-input controls (A1–A3) each reached an automatic countdown shutdown. The screen showed ARMED, key up, diff 0000, and zero read errors.
- **B (confirmation):** a fresh POWER press of 140 ms (7 samples) was accepted. The orange "CONFIRMATION ACCEPTED – INERT PAYLOAD (halted)" / INERT HALT screen appeared. Pending went 0000 to 4004 with 7 old-mask rejects. This physically confirms pending bit 2 and the corrected mask. It strongly supports, but does not prove, the OBS-004 explanation that the old 0x1fff mask would have rejected the press.
- **C (hardware recovery):** from INERT HALT the owner held POWER for about 10 s. The device restarted by itself, recovery came up, the default countdown expired and it powered off. A later normal power-on also started and shut down normally. SYS_CTL1 read 004F after the reset versus 200F on normal boots, which is consistent with documented wake flags but is not a general boot-origin classifier.
- **D (restore):** the host restore was verified. The owner confirmed Koriki boots and shuts down normally.
- **Supplementary checks (after Koriki):** RQ2 was reinstalled for two more runs. A post-Koriki first boot (CTL1 2017, CTL3 4280, CTL2 0A80) shut down normally. In a reset from INERT with POWER kept held, the screen showed "POWER key HELD – release it first (not armed)". The held key was not taken as a confirmation, and the device shut down after release.
- **Total:** seven owner-observed automatic shutdowns and no red failure screen.

What it establishes: the PB-1 RQ2 physical recovery qualification is met for the deliberate INERT HALT path. That covers fresh confirmation, hardware restart from a halted CPU, the default shutdown, rejection of a held key, and verified restoration.

What it does not establish:
- Recovery from arbitrary Linux-created hardware states.
- The cause of the OBS-005 shutdown failure, which remains unresolved. No failure window was captured and neither the starting state nor the fault was reproduced.
- Any reliability guarantee or transport fix. Seven clean shutdowns are encouraging only.
- Any Linux approval. Modern Linux was still physically untested at that point and needed a separate L0 review and owner approval.

EVIDENCE:
- /home/user/ATM7039S/baremetal/physical/2026-12-02-recovery-RQ2/README.md
  - Scope/provenance and artifact identity: lines 3–12.
  - Retrospective clarification of OBS-005: line 16.
  - Test sequence and the A/C register table: lines 18–32.
  - B confirmation and pending bit: lines 34–51.
  - C hardware recovery and register interpretation: lines 53–57.
  - D restore: lines 59–61.
  - Host log reconciliation and hashes: lines 63–84.
  - Supplementary post-Koriki and held-button tests: lines 98–109.
  - Qualification verdict and next gate: lines 118–126.
- /home/user/ATM7039S/evidence/observations/README.md line 10 (OBS-006 summary).
- /home/user/ATM7039S/specifications/linux-bringup-readiness.json line 46: PB-1 is "ready-with-restrictions", physical_recovery_qualification_passed is true, obs_005_cause is "unresolved".
- /home/user/ATM7039S/reports/recovery-and-instrumented-linux.md line 7 (OBS-006 satisfies PB-1 for INERT HALT; Linux recovery untested).
- /home/user/ATM7039S/baremetal/recovery/README.md lines 5 and 31 (R/RQ2 "physically qualified for the specific RQ2 procedure in OBS-006").
- /home/user/ATM7039S/baremetal/physical/2026-12-03-linux-L0/README.md line 106 (later closes the missing supplementary install-log gap).

EVIDENCE CLASS:
- **Shutdowns, restart from INERT, held-key indicator and Koriki boot/shutdown:** physical observation. These rest on owner reports and photographs. Power-off was seen by the operator, not measured on a rail.
- **Register hex values (SYS_CTL0/1/3, CTL2, pending):** physical observation, read off the device screen. They are not direct rail measurements.
- **Host prepare/restore logs and hash matches:** physical observation. These are host tool logs that the repository inspected independently.
- **Corrected mask accepting the press, and the old 0x1fff mask explaining OBS-004:** physical observation for the corrected mask. The OBS-004 link is a hypothesis that this run strongly supports but does not prove.
- **CTL1 bit 13/bit 6 as wake-origin flags:** source-derived interpretation of documented flags, consistent with what was observed. It is not established as a classifier.
- **PB-1 satisfied for the INERT HALT path, and the next-gate rules:** decision.
- **OBS-005 failure not caused by the SD write or shutdown method; no reliability claim:** hypothesis left unresolved. The record makes no reliability claim.

UNCERTAINTY:
- The OBS-005 intermittent shutdown cause is still unresolved. Neither the original starting state (CTL3 42A0) nor the fault was reproduced, and the instrumentation itself could change timing.
- There were no rail or current measurements. Rest and hold durations were instructed or estimated, not timed.
- Full videos were not independently reviewed; only single frames were. Error counts apply only to the captured frames.
- In the first C run the HELD/not-armed state was not observed. The supplementary test covers that gap, but the arming transition itself was not photographed.
- Seven shutdowns are not a statistical reliability result.
- The OBS-006 record says the supplementary installation log was not supplied. That is now stale: OBS-007's README (line 106) later supplied and reconciled it.
- Recovery after Linux falls outside OBS-006. It was later observed only for the specific OBS-007 CP11 failure. Arbitrary Linux hangs remain uncovered.

### Answer X86 (to question H10)
ANSWER: OBS-006 (2026-12-02) was a physical, owner-run qualification of the recovery-only RQ2 build on the original ATM7039S RG35XX. The test setup: profile R, package rq-4ec4cb1f55fbc, stage r3-96e78a2cbcf8a, diagnostic format rcv-diag-2, uImage SHA-256 867f2fcb…, tested source 9677eb5. It ran on battery only from the spare Koriki v1.0 card, with no Linux payload.

The initial session ran in this order:
- **A (three no-input controls):** each counted down and shut down automatically. The registers read SYS_CTL0 E0CB, CTL1 200F, CTL3 4080 and CTL2 0680, with 0 read errors.
- **B (confirmation):** one press of 140 ms / 7 samples was accepted, and the orange "CONFIRMATION ACCEPTED – INERT PAYLOAD / INERT HALT" screen appeared. Pending bit 2 asserted physically (pend 0004 → 4004). The old-mask reject counter reached 7. This strongly supports the OBS-004 explanation that the earlier 0x1fff mask rejected confirmation.
- **C (hardware recovery):** holding POWER about 10 s from INERT HALT gave an automatic restart into recovery (CTL1 004F, CTL2 4680, pending 4000). The countdown then shut the device down. A later manual power-on also booted normally and shut down.
- **D (restore):** the host restored the card at 12:55:42-05:00 and the checks passed. The owner then attested that Koriki boots and shuts down normally.

A supplementary session followed after Koriki had run, with RQ2 reinstalled:
- The post-Koriki control started from a different PMIC state (CTL1 2017, CTL3 4280, CTL2 0A80) and still shut down.
- The owner held POWER through a reset from INERT HALT. The screen showed "POWER key HELD – release it first (not armed)" (CTL2 A680, pending 2000), so the held key was not taken as a fresh confirmation. The device shut down after release.

That makes seven owner-observed automatic shutdowns with RQ2 and no red failure screen. The record also retroactively clarifies OBS-005's starting and recovery conditions.

What it establishes: the defined PB-1 / RQ2 physical recovery qualification is satisfied for the deliberate INERT HALT path, on this one device and under this exact procedure. That covers the no-input default shutdown, fresh confirmation, hardware reset recovery, held-button rejection (which closes the earlier gap) and verified restore. The repository records R/RQ2 as "physically qualified for the specific RQ2 procedure in OBS-006". This qualification was the basis for the GO decision on the L0 experiment.

What it does not establish:
- Recovery from arbitrary Linux-created hardware states.
- A statistical reliability guarantee or a transport fix.
- The cause of the OBS-005 SYS_CTL3 write/verify failure, which remains unresolved and was not reproduced.
- Causation from the CTL3 starting values (4080 or 4280 here versus 42A0 in OBS-005).
- Any new authorization.

EVIDENCE:
- Scope, build hashes and provenance: baremetal/physical/2026-12-02-recovery-RQ2/README.md L3–12.
- OBS-005 clarification: same file, L14–16.
- Test sequence, seven shutdowns and A/C register table: same file, L18–32.
- B confirmation and pending-bit evidence: same file, L34–51.
- C hardware recovery and its limits: same file, L53–57.
- D restore: same file, L59–61.
- Host-log reconciliation: same file, L63–84.
- Supplementary post-Koriki and held-button tests: same file, L98–109.
- Qualification summary and next gate (PB-1, limits): same file, L118–126.
- Index entry: evidence/observations/README.md (OBS-006 row).
- Profile disposition: baremetal/recovery/README.md L31.
- Use as the L0 GO basis: reports/l0-first-boot-readiness.md L7, L32, L87.
- Later closure of the missing supplementary RQ2 preparation log: baremetal/physical/2026-12-03-linux-L0/README.md, "Host archive reconciliation" (~L95–103).
- Later cross-study framing: research/adb/shutdown-report.md L10; research/adb/measurement-safety-research.md L181.

EVIDENCE CLASS:
- Countdown shutdowns, INERT HALT screen, automatic restart, held-key rejection and owner-reported Koriki boot/shutdown: physical observation. These are owner-reported, with screen frames; power-off was seen by the operator, not measured on a rail.
- Register hex values (SYS_CTL0–3, pending bits): physical observation, transcribed from on-screen diagnostics.
- Host restore and hash checks: physical observation (tool-verified host logs).
- Firmware baseline hashes: original firmware (Koriki uImage 1b79…, release image d5bd…).
- Old-mask rejection explaining OBS-004, and the wake-flag reading of CTL1 XOR 2040: hypothesis. These are strongly supported or "consistent with" documented flags, but not proven.
- PB-1 qualification satisfied, "physically qualified" status and the L0 GO: decision.
- Recovery from Linux-created states and the cause of OBS-005: hypothesis, unresolved.

UNCERTAINTY:
- This is a single device with an unrecorded board revision. Seven shutdowns are not a reliability statistic.
- There was no rail or current measurement, and the full videos were not independently reviewed.
- Rest and hold durations were not timed independently. The arming transition after the held-key reset was not photographed.
- The OBS-005 failure cause is still open. RQ2 captured no failure window, and adding instrumentation could change timing.
- Recovery from states created by Linux is not covered by this record. OBS-007 later exercised one Linux failure path separately.
- Stale statements: OBS-006 L100 and reports/l0-first-boot-readiness.md L87 say the supplementary RQ2 installation log was never supplied. The later OBS-007 record (baremetal/physical/2026-12-03-linux-L0/README.md, ~L103) says that log (prepare-20261202-131334.json) was supplied and closes the gap. It adds no screen or timing evidence. OBS-006 itself was left unchanged.
- [redacted: one sentence about tooling removed for blinding]
