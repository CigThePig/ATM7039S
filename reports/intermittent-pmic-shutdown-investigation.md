# Intermittent recovery shutdown investigation

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

**Status at the time of this report: root cause UNRESOLVED. No defect in the termination decisions or in the transport's agreement with the stock U-Boot driver was found. Four hypotheses explain the physical screen equally well, and the screen that was photographed cannot tell them apart. The new image (`rcv-diag-2`) is a diagnostic revision, not a fix. Its power-down decisions (gates, writes, masks, order, single attempt, stop before EN_S1) are unchanged. Its failure screen separates the hypotheses. Automatic shutdown reliability is NOT physically established.**

Evidence classes as in [AGENTS.md](../AGENTS.md):
* *phys*: owner observation.
* *vendor* / *mainline*: driver source.
* *exec*: compiled instructions under isolated emulation with declared models.
* *derived*: follows from source or the other classes.
* *hyp*: hypothesis.

Every conclusion is labelled **physically demonstrated**, **source-supported**, **model-supported**, **hypothetical**, **contradicted** or **unresolved**. Machine-readable summary: [evidence/linux/part4-shutdown-investigation.json](../evidence/linux/part4-shutdown-investigation.json). Physical record: [OBS-005](../baremetal/physical/2026-12-02-recovery-RQ/README.md). Operator guide: [baremetal/recovery/PHYSICAL-TEST-GUIDE.md](../baremetal/recovery/PHYSICAL-TEST-GUIDE.md).

## 1. Tested revision and image

| Item | Value |
|---|---|
| Source revision | `307899b066012ea128cfb23228b8626bef868dd8` |
| Package / recovery build / diagnostics | `rq-91293d36db673` / `r3-4fab1e8c876d1` / `rcv-diag-1` |
| uImage | 48 440 bytes, SHA-256 `49f113eb15018fb1c965122c51e6677ad493d544f5e4b2e562e05df11c7afeda` (profile R, no payload) |
| Artifact | [run 46842216538](https://github.com/CigThePig/ATM7039S/actions/runs/46842216538/artifacts/15583784935) |
| Reproduction (this phase) | `package.py tested --which rq` rebuilds stage `918e7cdb…` and uImage `49f113eb…` **bit for bit** from Git history (Clang/LLD 18.1.3). It is also a CI step and a test. |

## 2. New physical observations (*phys*, OBS-005)

The owner reported these runs. The photographs and videos were not uploaded. Only the digits the owner relayed are used here.

* **Control 1 (no input): FAILED, safely.** The stage booted and counted down. Countdown frame (≈11 s): ARMED, samples 198, all error counters 0, CTL2 `0A80`, ref `0A80`, diff/pend `0000`. At 0 s the stage showed `SHUTDOWN FAILED - NOT RETRIED` / `SYS_CTL3 write/verify failed: stopped before EN_S1` / `SYS_CTL3 42A0>42A0` / `SYS_CTL1 0000>0000`. Other register digits on the photograph are not used: they were not confirmed against the original image.
* **Control 2 (no input, repeat): apparent automatic power-off.** This is an operator report. The POWER OFF screen was not seen. The register sequence of this run is not verified.
* **Not recorded:** the starting condition of either run, and how the device was recovered between them.

**Derived from the rcv-diag-1 source** (*derived*, model-supported: the exact tested image reproduces the line under every model in §8):

1. The displayed "after" value starts at 0. `pmic_read()` stores a value only on success, and `pmic_write_verified()` skips the read-back when the write transfer fails. So `42A0>42A0` means three things. The initial read returned `0x42A0`. The write transfer returned **OK**: `FIFOSTAT.CECB` was seen without `RNB`. The read-back transfer also returned OK, with `0x42A0` (status `ST_INVALID`).
2. Step 1 (`SYS_CTL0`) was written and verified first.
3. EN_S1 was never attempted. `SYS_CTL1 0000>0000` is the zero-initialised display of a step that was not reached, not a register value. rcv-diag-1 had a display defect here (§10).

## 3. Historical shutdown evidence

| # | Observation | Image | Start state | Trigger | Result | Relevant values | Basis | Open |
|---|---|---|---|---|---|---|---|---|
| 1 | PR #11 diag-2 (OBS-003) | `d2-7433e5718b802` (`dd14f99`, image `6c0ffd94…`) | first boot of the day not recorded | end of export | powered off, stayed off, Koriki booted after restore | at capture: SYS_CTL0 `e0cb`, SYS_CTL1 `004f`, SYS_CTL2 `2680`, SYS_CTL3 `4080`; I2C1 STAT `0094`, CMD `0f35`, FIFOSTAT `0001`, CLKDIV `0010` | *phys* (operator attestation + capture before shutdown) | register sequence not observed |
| 2 | PR #12 part 3 R control (OBS-004) | `r3-072b7b9f1b82a` (`2d211b0a…`) | not recorded | deadline | powered off; partial magenta banner | samples 698, no errors | *phys* (operator) | sequence not observed |
| 3 | PR #12 part 3 R confirmation (OBS-004) | same | not recorded | input failure (probable) | black ≈ 2–3 frames after "released – arming" | invalid ≥ 1 | *phys* + *derived* (§5 of the [phase-1 report](physical-recovery-confirmation-investigation.md)) | most probably the software power-down. Not a verified shutdown; classified as **black screen, cause inferred** |
| 4 | RQ control 1 (OBS-005) | `r3-4fab1e8c876d1` (`49f113eb…`) | not recorded | deadline | **SHUTDOWN FAILED** at step 2 | SYS_CTL3 `42A0>42A0`; CTL2 `0A80` | *phys* (screen) | transfer status detail, mechanism |
| 5 | RQ control 2 (OBS-005) | same | not recorded (possibly after a long-press reset) | deadline | apparent power-off | — | *phys* (operator) | sequence not observed |

Explicit power-offs (1, 2, 5): three apparent successes and one explicit failure (4). Observation 3 is not counted. No observation recorded `SYS_CTL3` during a successful sequence.

**`SYS_CTL3` and `SYS_CTL2` differences between OBS-003 and OBS-005** (source-supported explanation, not verified):

* `0x4080 → 0x42A0` adds bits 9 and 5. Bit 9 is `S2S3TOS1_TIMER_EN`. Both the mainline `atc260x-poweroff.c` probe and the vendor `atc260x-pm.c` probe set it ("delay … from S2/S3 to S1 to avoid DDR init failure in bootloader"). Bit 5 is the vendor pstore tag `GAUGE_ICM_EXIST` (`atc260x-pstore.c`).
* `0x2680 → 0x0A80` clears the latched LONG_PRESS pending bit 13 and changes `ONOFF_PRESS_TIME` (11:10) from 01 to 10. The vendor onoff driver programs bits 10–14 and clears the pending bits.
* Both changes are what a stock Koriki (vendor kernel) boot leaves behind. The owner booted Koriki after restoring the card (Part 3 phase D), so this is expected. The values also show that `SYS_CTL3` and `SYS_CTL2` keep their contents through a power-off: these registers sit in the PMIC's always-on part (*derived*).
* Neither difference touches the masked bits 15:14 or the termination prerequisites. This is **not a demonstrated cause**.

## 4. Implementation reviewed

* **Transport** `baremetal/diag/pmic.c` (pinned, unchanged since PR #11). `pmic_read` writes CTL=0x80, DATCNT=2, the TXDAT address/index/address|R bytes and CMD `0x8f35`. It polls `FIFOSTAT` (RNB first, then CECB; 500 ms plus an iteration cap) and reads RXDAT twice. `pmic_write` uses the same framing with two data bytes and CMD `0x8d05`, then reads CMD back and polls the same way. The error path writes FIFOSTAT=RNB and FIFOCTL=6 and waits (bounded). `pmic_write_verified` reads, writes only if the value differs, then reads back and requires full-register equality (no read-back for `SYS_CTL1`).
* **Instruction identity.** With addresses normalised, `pmic_read` and `pmic_write_verified` (with the inlined write, wait and recover), `timer_now` and `elapsed_ms` are **instruction-identical** in r3-072b and r3-4fab. `power_down()`, `pmic_identified()` and `read_ctl2()` are **source-identical** between the two tested revisions. The transfer functions have been unchanged since the physically tested diag-2 revision `dd14f99`. Only `pmic_bus_ready()`'s probe order changed (e6546e8). *Derived.*
* **Order:** `SYS_CTL0` (mask `ffe0` → `e040`), `SYS_CTL3` (`c000` → `0000`), `SYS_CTL1` (`0001` → `0000`). Gates: bus ready, SADDR `0x00ca`, EN_S1 = 1, ONOFF_LONG wake enabled. Preserved.

## 5. `SYS_CTL3` register semantics (source-supported)

| Bits | Field | Source | `0x42A0` |
|---|---|---|---|
| 15 | EN_S2 | mainline `atc2603c.h`; vendor `atc260x-pm.c` | 0 |
| 14 | EN_S3 | same | **1** |
| 13 | S3_TIMER_EN | mainline | 0 |
| 12:10 | S3_TIMER | mainline | 0 |
| 9 | S2S3TOS1_TIMER_EN | mainline, vendor (set at driver probe) | 1 |
| 8:7 | S2S3TOS1_TIMER | mainline | 01 |
| 5 | pstore GAUGE_ICM_EXIST | vendor `atc260x-pstore.c` | 1 |
| 4 | pstore FW_S2 | vendor | 0 |

* The vendor `_atc260x_pm_powerdown(deep)` sets EN_S2/EN_S3 := `deep ? 00 : 01` before clearing EN_S1. The mainline `atc2603c_do_poweroff` does the same. With a battery and no charger both choose deep (00): exactly our target.
* Because both stock drivers set bit 9 at probe, **every stock power-off performs this same EN_S3 clear from a `0x42A0`-like state**. No source documents EN_S3 as read-only, write-protected or conditional, or bits 15:14 as pending or status bits.
* Neither stock driver reads `SYS_CTL3` back after the write: the vendor direct-access `setbits` reads, modifies and writes; mainline uses `regmap_update_bits` with `REGCACHE_NONE`. So the stock software never verifies this transition. A silent failure there would leave EN_S3 set (S3 instead of S4) and go unnoticed.
* The vendor core comments that a read-back mismatch "can be normal because of pending and read-only status bits". Nothing in `SYS_CTL3` is documented as such.
* Neither stock driver documents a write-to-read delay. The vendor suspend path retries the `SYS_CTL3` update up to 10 times with `mdelay(1)`, but only when the **transport** returns an error. Vendor U-Boot uses `mdelay(10)` after some PMIC writes in `check_power()`, with no stated reason.

## 6. I2C transaction analysis

| Fact | Basis |
|---|---|
| `pmic.c` reproduces stock U-Boot `i2c_transfer()` exactly: no STAT clear, no controller disable, no bus-busy check, CECB never cleared explicitly | vendor U-Boot `owl_i2c.c` (pinned) |
| After U-Boot's last transfer: `FIFOSTAT = 0x1` (CECB still set), `CMD = 0x0f35` (EXEC bit cleared), `STAT = 0x94` (BBB clear) | *phys* OBS-003 capture |
| ⇒ CECB is **sticky**; nothing in our transport clears it; the only event that can clear it before the next poll is the controller starting the next command (timing undocumented) | *derived* |
| ⇒ CMD.EXEC self-clears when the command list completes: an independent completion indication | *derived* from OBS-003 |
| The vendor **kernel's own power-down transport** (`atc260x-i2c.c` direct access) wraps **every** transfer: `STAT = 0xff`, `CTL = EN|PUEN`, transfer, `CTL = 0`. Its header says CTL.EN "resets the status machine to IDLE" | vendor kernel |
| Mainline `i2c-owl.c` resets the controller (EN off, 1 ms, EN on, STAT = 0), resets the FIFOs and **waits for STAT.BBB = 0** before every transfer, and disables the controller after it | mainline v6.12 |
| Back-to-back transfers in the termination path: SADDR, CTL1, CTL0, then R/W/R per step with no gap. Power-key polling transfers are ≥ 20 ms apart | source |
| Minimum bus time at SCL ≤ 1 MHz: write ≥ 37 µs, read ≥ 47 µs. A real completion at the first FIFOSTAT poll (well under a microsecond after the command) is impossible | *derived* (I2C framing) |

**Conclusion:**

* The transport matches the stock U-Boot driver; that is not a defect by our reference.
* The two other stock-family drivers are more conservative at transfer boundaries, and the vendor's own power-down path is one of them.
* The sticky CECB makes a **stale completion indication** physically possible. It is not demonstrated.
* An immediate RXDAT read after a stale CECB would corrupt reads. The absence of read anomalies in ≈ 1 000 polled reads and in back-to-back prerequisite reads argues that such stale indications, if they occur, are rare (*derived*, weak).

## 7. Hypotheses

| ID | Hypothesis | Status | For | Against / limits |
|---|---|---|---|---|
| H1 | **Stale or premature completion:** the write's poll saw the previous read's sticky CECB while the write was still running. The next transfer's CTL/TXDAT writes then aborted or corrupted it, and the read-back returned the old value | **Hypothetical, plausible** (no direct evidence) | sticky CECB (*phys*); no CECB clear or idle check in our and U-Boot's sequence; vendor power-down transport and mainline reset the controller and check BBB; matches "write OK, read-back OK, unchanged"; intermittent by nature. *exec*: the exact tested image under this model reproduces the photographed line | no read anomaly ever observed; the stock U-Boot sequence is used routinely; abort-on-CTL behaviour undocumented |
| H2 | **Controller not idle** (STAT.BBB) when the write command was issued; command dropped | **Hypothetical** | mainline checks BBB before every transfer | OBS-003 shows BBB clear after U-Boot's last transfer; no evidence of busy states |
| H3 | **Delayed visibility:** the PMIC applies writes to its always-on registers asynchronously; the immediate read-back saw the old value | **Hypothetical, plausible** | `SYS_CTL3` keeps its value through power-off (*derived*); always-on logic is commonly slow-clocked (*hyp*); *exec* reproduces the photographed line | no source documents a delay; step 1 (same register bank) verified immediately in the same run and in every other run |
| H4 | **Stale read-back:** the read returned old data while reporting success | **Hypothetical** | *exec* reproduces the line | requires a controller or RX FIFO fault with no documented mechanism |
| H5 | **PMIC refused the EN_S3 clear** in this state (bit 9 set, or another condition) | **Contradicted as a deterministic cause; residual intermittent form unresolved** | — | stock power-offs perform this exact transition from bit-9-set states; the repeat run (very likely the same state) powered off |
| H6 | **Write lost or corrupted on the bus** (electrical glitch; PMIC ACKed but did not latch) | **Unresolved** | — | no evidence; RNB would flag a NACK; a corrupted ACKed write could hit another register (a safety concern noted for the follow-up) |
| H7 | **Regression from the rcv-diag-1 diagnostics** | **Not supported** | first failure appeared with this image | transport instruction-identical; `power_down()` source-identical; the changes add RAM-only drawing and counters before the countdown ends. A pure timing effect cannot be excluded for timing-dependent H1–H3 |
| H8 | **Starting-state dependence** (`SYS_CTL3` `0x42A0` vs `0x4080`, `SYS_CTL2` `0A80` vs `2680`) | **Unresolved / not supported** | the failure run started from `0x42A0` | the masked write is independent of bits 13:0 (*exec*: success from `0x4080`, `0x42A0`, `0x4000`, `0xC2A0`, `0x0220`); the start state of the successful repeat is unknown |

**Ranking by evidence:** H1 ≈ H3 > H4 ≈ H2 > H6 > H8 > H7. H5 is contradicted as a deterministic cause. **No hypothesis is confirmed.**

## 8. What the offline models show (model-supported)

The exact physically tested image `49f113eb…` was run under four declared models. The emulator models are in `baremetal/recovery/emulate.py`: `KeyPmic` and `TermI2c1`, scenario key `term_faults`. The four models:

* **write ignored:** the PMIC ACKs but does not apply the write;
* **delayed visibility:** 30 ms;
* **stale CECB:** the write is aborted by the next transfer's CTL write;
* **stale read-back:** one read.

Under each model, the image shows **exactly the photographed lines**: `SYS_CTL3 write/verify failed: stopped before EN_S1` and `SYS_CTL0 E0DF>E05F  SYS_CTL3 42A0>42A0  SYS_CTL1 0000>0000`. It never writes EN_S1, and with no fault it powers off. **The photographed screen therefore cannot distinguish H1, H3 and H4 (or H6).** This is a property of the old diagnostics, not a reproduction of the physical mechanism. The SYS_CTL0 values in the model are synthetic.

## 9. Confirmed defects

* **Termination decisions:** none found. The sequence stopped exactly as designed: fail closed, no EN_S1, no retry.
* **Diagnostic defect (rcv-diag-1, confirmed by source and exec):** a step that was never attempted was displayed as `0000>0000`, which looks like a register transition. Transfer status, controller state and timing were not shown, so the failure could not be classified.
* **Transport:** no defect relative to its reference (stock U-Boot). The divergence from the vendor kernel's power-down transport and from mainline is recorded as the leading candidate for a later correction (§13). It is not applied, because nothing demonstrates that it is the cause.

## 10. Implemented diagnostic changes (rcv-diag-2)

Source: `baremetal/recovery/main.c` (termination section), `baremetal/recovery/pmic_obs.h` and `baremetal/recovery/build.py`.

1. **Transfer observation without touching the pinned transport.**
   * `pmic_obs.h` is force-included only when the recovery build compiles `pmic.c`. It renames `i2c_write32` / `probe_read32` to wrappers, so `pmic.c` stays byte-identical and diag-2 is unaffected.
   * Each wrapper performs the original access first and in the original order.
   * Only while `power_down()` runs, the wrapper records per transfer: the command, the bytes queued, every FIFOSTAT poll (count, first and deciding value), the transport's own CMD read-back, the error path, and T0 after the command and after the deciding poll.
   * It also takes **one CMD read and one STAT read** right after the deciding poll. These two reviewed read-only registers are the only added hardware accesses. The fault state is saved and restored around them, so a fault in an observation read is not mistaken for a transfer fault.
   * `build.py` checks that `i2c_write32` is called only by the wrapper, and the wrapper only by `pmic.c`'s transport functions.
2. **Termination record (RAM, `.bss`)** per step: register, mask, target, original, intended and observed value with presence flags, and the transfers it made. Result classes: verified / already set / issued / power stayed on / initial read failed / write failed / read-back failed / mismatch-unchanged / mismatch-masked bits / mismatch-other bits / not attempted. Prerequisite values and their statuses are recorded too. A value is shown only if a successful transfer returned it.
3. **Bounded read-only window** after a failed step 1 or 2:
   * re-reads of that register at 1, 2, 5, 10, 20, 50, 100 and 200 ms, then `SYS_CTL1` and `SYS_CTL0` once;
   * classified as unchanged throughout / became target later / target at first re-read / unstable / read errors / timer fault / no time base;
   * it is skipped without a verified time base and stops on a timer fault;
   * no write, no retry, and **the decision was already made**: EN_S1 is never attempted after a failed step, whatever the window shows.
4. **Failure screen**:
   * the category line, plus "+ CONTROLLER ANOMALY" when a completion was accepted while CMD.EXEC or STAT.BBB was still set, or earlier than the physical minimum;
   * the step table, with `NOT ATTEMPTED` rows;
   * the transfers of the failed step, with flags `EARLY` (< 36/46 µs), `EXEC`, `BUSY`, `P1` (completion seen at the first poll, physically impossible for a genuine transfer) and `RCV` (error path);
   * the window samples and their class, the post-window `SYS_CTL1`/`SYS_CTL0`, and the key counters.
5. **Starting state:** `SYS_CTL0/1/3` read once after the identity check, before the countdown. They are shown on the countdown and POWER OFF screens, so a successful run also leaves its starting values on video. Nothing is added between the critical writes.
6. Diagnostic format `rcv-diag-2`; the `SYS_CTL2` correction (`0x1ffb`/`0x6004`) is unchanged.

## 11. Corrective changes

**None to the power-down behaviour.** No delay, retry, verification policy or transport change was applied, because none is established as the fix (§13 says which result would justify which change). The menu issue (option 7 closing the window) could not be reproduced without Windows; the guide uses the working direct command `ATM7039S-BareMetal.cmd prepare-recovery`. Operator safeguard: `prepare-recovery` now refuses any image other than the one named in the **current** approval request, even if an earlier image is still approved on that computer (test `test_previous_approved_image_cannot_satisfy_a_new_request`).

## 12. Offline model limitations

* The I2C controller and PMIC models are declared hypotheses. Each emulated transfer completes within the same CMD write. Modelled time advances 0.1 ms per T0 read, so emulated transfer durations are artifacts, and `P1` appears on every emulated transfer.
* `EARLY` is tested with a 1 µs/read T0 schedule.
* Power removal stops the emulation inside the EN_S1 write. Step 3 is therefore never classified in RAM, which is also true on hardware.
* No model is evidence for the physical mechanism.

## 13. Regression and verification results

| Check | Result |
|---|---|
| New suite `tests/test_part4_shutdown_reliability.py` (8 static + 21 emulation) | **29/29 PASS**. Covers success from both PMIC states, legitimate alternative start states (re-entry), register already at target, write reported OK but unchanged, delayed visibility, stale completion (EXEC/BUSY, EARLY), stale read-back, write NACK, write timeout, read-back failure, other-bit change, failure of step 1, timer fault in the window, invalid and unreadable prerequisites, an unreadable `SYS_CTL3`, power staying on after EN_S1, record bounds, and the tested image under all four models |
| `tests/test_part4_recovery_confirmation.py` (SYS_CTL2 correction, tested r3 image, confirmation paths) | 34/34 PASS |
| `tests/test_part3_recovery.py` (R/L0/L1/L2 stage, handoff, termination, L2 record and export) | 32/32 PASS |
| `tests/test_part4_operator.py` (approval, exact hash, card checks, restore) | 12/12 PASS (+1 new test) |
| Firmware-backed (original Koriki U-Boot, PR #10 models; Part 3 rebuilt as `p3-8b46f5b5849ff`) | **9/9 PASS** across two runs ([evidence](../evidence/linux/part4-shutdown-firmware-validation.json)). Run 1 (no new injection): direct boot, L0, L1 and the L0 equivalence control to `init_IRQ`; L2 to its known S0 model boundary; R confirmed → INERT. The three power-down cases (R timeout under both PMIC models, corrupted kernel) **stopped at I2C1 STAT `0xb0174008`**, which the PR #10 I2C model does not hold. The guard refuses to invent the value, and the new observation reads it. Run 2 declares the physical OBS-003 value `0x94` for those display-only reads (`tools/part3_validate.py`, listed in the run's injections): all four pass. The OBS-003 PMIC case writes `SYS_CTL0` then the EN_S1 clear; `SYS_CTL3` already holds the target in the PR #10 model, so the unchanged rule skips it |
| Part 2 Linux reference | rebuilt locally: **identical** to the committed manifest (every boot file, kernel and userspace artifact) |
| CI | see the pull request (recovery-qualification, part3-profiles, offline, Windows operator) |

**What the next physical result would justify:**

| rcv-diag-2 failure screen shows | Indicates | Candidate correction (next assignment) |
|---|---|---|
| `MISMATCH: UNCHANGED + CONTROLLER ANOMALY`, flags `EXEC`/`BUSY`/`EARLY`/`P1` on the write | H1/H2 | accept a termination transfer only with CECB **and** CMD.EXEC clear (and STAT.BBB clear), and/or wait for idle before each transfer, as the vendor power-down transport and mainline do |
| `window: BECAME TARGET LATER` | H3 | bounded read-only verification window before EN_S1 (target seen and stable), with its safety argument |
| `window: TARGET AT FIRST RE-READ` | H4 (or H3 < 1 ms) | discard the first read-back after a write, or re-verify once more, read-only |
| `UNCHANGED throughout`, no anomaly flags | write not applied (H5 residual / H6) | further research; no blind change |
| three clean power-offs | nothing new | the failure rate is unknown (≈ 1 in 4 so far). Three successes are a practical threshold, not proof (p ≈ 0.4 even at a 1-in-4 failure rate) |

## 14. New build identities

| Item | Value |
|---|---|
| Package build | `rq-4ec4cb1f55fbc` |
| Recovery build | `r3-96e78a2cbcf8a` |
| Diagnostic format | `rcv-diag-2` |
| Stage R | 59 688 bytes, SHA-256 `69be8b7b0e6362079d4c1b086c2c9453739cd97025656691f089a2abba8c6e4f` |
| uImage (profile R, no payload) | 59 752 bytes, SHA-256 `867f2fcba4961e647690cd8f7e0b634e99b4b09325c4ec7649659d5b8b1df27e` |
| Approval | inactive request [approval-request-rq.json](../baremetal/recovery/approval-request-rq.json); code `APPROVE 867f2fcb`; `approvals.json` empty |
| Part 3 profiles (shared stage code) | `p3-8b46f5b5849ff` (local rebuild; L0/L1/L2 unapproved) |

The previous images and manifests are unchanged in history and are reproduced by `package.py tested --which r3|rq`.

## 15. Remaining uncertainties

* The physical mechanism (H1–H6).
* Whether the failure depends on the starting state.
* The failure rate.
* Whether the observation reads change the timing enough to mask a sub-microsecond race. A clean run with rcv-diag-2 is therefore weaker evidence than a clean run with rcv-diag-1.
* The T0 frequency (nominal 24 MHz, not measured).
* The I2C SCL frequency. CLKDIV `0x10` gives ≈ 94 kHz by the mainline formula; not measured.
* Whether an ACKed but corrupted write could reach another register (H6).
* The menu-option-7 window closing on Windows.

## 16. Revised physical procedure

[PHYSICAL-TEST-GUIDE.md](../baremetal/recovery/PHYSICAL-TEST-GUIDE.md):

* **Phase A:** three consecutive no-input shutdowns from the same starting condition (off ≥ 30 s, normal power-on), recording the `PMIC at start` line. On any failure: photograph, stop, recover by the PMIC long-press reset (one further automatic attempt, filmed). After a second failure, use the PR #11 last-resort procedure.
* **Phase B** (one confirmation press), **Phase C** (long-press recovery) and **Phase D** (restore) follow only after Phase A has been reviewed.
* L0, L1 and L2 stay excluded.

## 17. Project qualification status

| Capability | Status |
|---|---|
| Corrected recovery image loads | Physically demonstrated (r3-4fab1e8c876d1) |
| Enhanced recovery diagnostics (rcv-diag-1) | Physically demonstrated |
| Undisturbed power-key polling | Physically demonstrated |
| Countdown progression | Physically demonstrated |
| Automatic shutdown | Previously demonstrated (3 apparent successes); **intermittent failure observed** (1 safe failure at `SYS_CTL3`); cause unresolved |
| Fail-closed termination (no EN_S1 after a failed step, CPU halted, no retry) | **Physically demonstrated** (OBS-005 control 1) |
| rcv-diag-2 diagnostics | Model-supported; not physically tested |
| Corrected operator confirmation | Not yet physically tested |
| INERT HALT entry | Not demonstrated |
| Long-press recovery from INERT HALT | Not demonstrated |
| Complete recovery qualification | Incomplete |
| PB-1 | Unresolved |
| Modern Linux physical execution | Not attempted |
