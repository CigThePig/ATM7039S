# Physical recovery confirmation failure

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

**Status at the time of this report: root cause identified offline with strong support, NOT physically confirmed. A corrective diagnostic image (`rcv-diag-1`) is ready for the next owner-approved experiment. The confirmation mechanism is not declared fixed.** Evidence classes as in [AGENTS.md](../AGENTS.md): *phys* (owner observation), *vendor* / *mainline* (driver source), *exec* (compiled instructions under isolated emulation with declared models), *derived*, *hyp*. Machine-readable summary: [evidence/linux/part4-recovery-confirmation-investigation.json](../evidence/linux/part4-recovery-confirmation-investigation.json). Operator guide: [baremetal/recovery/PHYSICAL-TEST-GUIDE.md](../baremetal/recovery/PHYSICAL-TEST-GUIDE.md).

## 1. Original recovery design

The Part 3 recovery stage ([report](recovery-and-instrumented-linux.md)) runs after the original U-Boot on every experimental boot. It shows a 15 s countdown and powers off by default (diag-2 PMIC power-down: three verified writes, one attempt). It polls the ATC2603C power key every 20 ms over I2C1 (`SYS_CTL2`, register `0x02`, bit 15) after the PMIC identity check (`SADDR == 0x00ca`). A confirmation is a press of 80 ms–2 s (≥ 3 samples) that starts after the key was seen released for 1 s and ends before the deadline. A sample is **invalid** if the read fails or if `SYS_CTL2 & 0x1fff` differs from its value in the first valid sample. An invalid sample cancels arming; five consecutive invalid samples end the window (`OUT_INPUT_FAILED`) and call the same power-down.

## 2. Tested revision and image

| Item | Value |
|---|---|
| Source revision | `b52ba6e7784d90e561acd9d8c4ce96f3aa44c762` |
| Part 3 build / recovery build | `p3-2a1a244fb5f8d` / `r3-072b7b9f1b82a` |
| Profile R uImage | 42 752 bytes, SHA-256 `2d211b0a745fb239ff772ba701a50b198abec318db953fcc9d3fc3babf623c46` |
| Manifest | [evidence/linux/part3-build-manifest.json](../evidence/linux/part3-build-manifest.json) (unchanged, historical) |
| Local reproduction (this phase) | `package.py tested` rebuilds stage `0b39fc1e…` and the uImage `2d211b0a…` **bit for bit** from the Git history of `b52ba6e` with Clang/LLD 18.1.3. CI repeats this in `recovery-qualification` and `part3-profiles`. |

## 3. Physical observations (*phys*, owner report)

The investigation relies on the owner's reported observations and the values read from two extracted video frames. The recordings have not been uploaded; no timestamp or value below was taken from video by this investigation.

Experiment A (Koriki v1.0 spare card, option 5, profile R, owner-approved for this exact image): the stage started, showed the profile R text and an advancing countdown, reached green ARMED, then a brief press. The screen changed to the yellow arming state for about two or three video frames, then went completely black. CONFIRMED and INERT HALT never appeared.

| Field | Before the press | Just before black |
|---|---|---|
| Countdown | 10 s | 10 s |
| Samples | 248 | 288 |
| Bounces / Too long | 0 / 0 | 0 / 0 |
| Invalid | 0 | **1** |
| State | ARMED | "POWER key released – arming" |

## 4. No-input control (*phys*)

Undisturbed boot. The countdown ran to 1 s. Then a frame showed a partially drawn magenta "POWERING OFF (recovery default action)" banner over the countdown screen, with samples 698 and bounces / too long / invalid all 0. The device powered off. This demonstrates the default power-down path and 698 consecutive error-free `SYS_CTL2` reads. It also shows that the last screen before a software power-off can be on display for less than one camera frame.

## 5. The observed input transition

ARMED → "released – arming" with invalid = 1 can only come from one code path: an invalid sample in state `IN_ARMED` sets `state = IN_WAIT_RELEASE` and forces `key = false`. A bounce, a too-long press and a too-short press cannot produce this display. Each changes another counter or keeps the state. The display was redrawn only when the countdown second, the state or the key flag changed. So **later invalid samples would not have changed the screen**: "invalid 1" is a lower bound, not a count. The black screen arrived 2–3 frames (≈ 70–100 ms) later. That matches five consecutive invalid samples at ~20 ms (~80 ms), followed by the power-down. With a single transient invalid sample, the stage re-arms after 1 s and keeps running. It does not go black.

## 6. Source analysis

* **Confirmation logic** (`baremetal/recovery/main.c`, `wait_for_confirmation`): reviewed line by line. No state-machine defect explains the transition. The documented code path in §5 does.
* **Transport** (`baremetal/diag/pmic.c`, reused unchanged and pinned): stock U-Boot `i2c_transfer()` sequence, `DATCNT = 2`, the index byte, a repeated start, two bytes MSB first, completion by `FIFOSTAT.CECB`, `RNB` → NACK with the stock FIFO reset, every wait bounded (500 ms by T0 plus an iteration cap). Status propagates to the caller. Byte order matches the loader and diag-2 (60 physical reads in OBS-003 and 698 in the control returned plausible values). The bus gate (`CMU_DEVCLKEN1` bit 15, `CTL.EN`, `CLKDIV`) and the identity are checked once and cached. Neither changes during a press. No transport defect was found. A transport failure during the press remains *possible* (H2) but has no identified mechanism.
* **Termination**: `power_down()` first waits (bounded) for the key bit to clear, showing a magenta "POWER-OFF PENDING" status bar while the key is held. It then draws "POWERING OFF" and performs the three writes. It never writes `SYS_CTL2`.

## 7. PMIC `SYS_CTL2` reconstruction

| Bit(s) | Name | Kind | Sources |
|---|---|---|---|
| 15 | ONOFF_PRESS | key level (live) | mainline `atc2603c.h`, `atc260x-onkey.c` (`kdwn_state_bm`); vendor `atc260x-onoff.c` (`kdwn_state_bitm`); vendor U-Boot `key_scan.c` |
| 14 | ONOFF_SHORT_PRESS | **pending, write-1-to-clear** | mainline `short_int_pnd_bm`; vendor `pnd_reg_w1c_bm`; vendor U-Boot clears 13/14 by writing 1 |
| 13 | ONOFF_LONG_PRESS | **pending, W1C** | as bit 14. Set at handoff in OBS-003 (`0x2680`) with bit 12 clear: **pending flags latch without the interrupt enable** (*phys* + *derived*) |
| 12 | ONOFF_INT_EN | configuration | mainline `press_int_en_bm` |
| 11:10 | ONOFF_PRESS_TIME | configuration | mainline / vendor (short/long threshold) |
| 9 | ONOFF_PRESS_RESET_EN | configuration | mainline; `0x2680` → 1 |
| 8:7 | ONOFF_RESET_TIME_SEL | configuration | mainline; `0x2680` → 01 (8 s, OBS-003) |
| 6, 5:3 | S2_TIMER_EN, S2TIMER | configuration | mainline header |
| **2** | **ONOFF_PRESS_PD** | **key-down pending, W1C** | mainline `kdwn_int_pnd_bm = ONOFF_PRESS_PD`, cleared together with 13/14 after a release; vendor ATC2603C table `kdwn_int_pnd_bitm = 1 << 2` and `int_reg_w1c_bm = pnd_reg_w1c_bm = (1<<14)|(1<<13)|(1<<2)` |
| 1 | ONOFF_PRESS_INT_EN | configuration | mainline `kdwn_int_en_bm` |
| 0 | PMU_A_EN | configuration | mainline header |

Sources (pinned, read for this phase): Linux v6.12 `include/linux/mfd/atc260x/atc2603c.h` and `drivers/input/misc/atc260x-onkey.c`; vendor `rg35xx-cfw/s500_kernel@81cc77b5 drivers/input/keyboard/atc260x-onoff.c`; vendor `rg35xx-cfw/u-boot_s500@0a557e37 drivers/input/key_scan.c`. Only register facts are used.

**Facts:** bit 2 is documented as a key-down interrupt-pending flag that both drivers clear by writing 1. It is not a configuration field. Reading has no documented side effect (both drivers clear explicitly). The mainline driver comments: "The hardware generates interrupt only when the onkey pin is asserted". So bit 2 is set at the press, not at the release. **Physical:** OBS-003 shows bit 13 latched with bit 12 = 0, so at least one pending flag latches without its interrupt enable. OBS-003 also shows bit 2 = 0 after the operator held POWER to switch on. That is consistent with the power-on press being a wake event in the off state rather than a key-down in S1 (*hyp*). **Not established:** whether bit 2 latches while bit 1 (`ONOFF_PRESS_INT_EN`) is 0, as on this unit. Nothing documents a short press as an autonomous power transition in S1. The only hardware action on the key is the long-press reset (bits 9:7).

**Consequence for the tested mask:** `0x1fff` covers bits 0–12 and therefore **includes bit 2**, a hardware-set latched status bit. If the press sets bit 2, every sample from the press onward differs from the reference. The stage never writes `SYS_CTL2`, so the bit stays set. Result: five consecutive "configuration changes", `OUT_INPUT_FAILED` and a software power-down roughly 80 ms after the press. That is exactly the observation.

**Original firmware behaviour.** Stock Linux handles the key by interrupt: on a key-down it disables the key interrupts, polls bit 15 every 200 ms until release, then clears 13/14/2 (W1C) and re-enables. Vendor U-Boot's `count_onoff_short_press` clears 13/14 by writing 1 and counts bit 14. Under the PR #10 models the Koriki boot path does not read `SYS_CTL2` at all (the Part 3 firmware-backed validation needed a declared injection). The bare-metal stage differs from the original software in two ways: it never clears the pending bits, and it does no interrupt handling. Neither is needed for a level-sampled key (bit 15). The stage must not treat the pending bits as configuration. It deliberately does not clear them: that would be a new PMIC write outside the reviewed allowlist.

## 8–9. Hypotheses and evidence

| ID | Hypothesis | Status | Evidence for | Evidence against / limits |
|---|---|---|---|---|
| H1 | The press latched `SYS_CTL2` bit 2, which `0x1fff` treats as configuration → 5 invalid → software power-down | **Supported but unconfirmed** (strong) | *vendor*/*mainline* bit 2 is the key-down pending W1C flag; *phys* bit 13 latched without its enable. *exec*: the **exact tested image** under a model with only this behaviour reproduces the screen (ARMED → "released – arming", invalid 1, samples frozen at the redraw) and goes to power-off 82 ms after the first press sample (281 ms including the key-release wait). It reaches INERT HALT when bit 2 is not modelled. | Bit 2 latching with `ONOFF_PRESS_INT_EN = 0` is not documented. Bit 2 was 0 after a held power-on (OBS-003) |
| H2 | PMIC read failures (NACK / timeout / abort) during button activity | Plausible, insufficient evidence | none specific | 698 + 248 undisturbed reads without error; no mechanism in the transport or the PMIC documentation |
| H3 | A different configuration bit (3–12, 0, 1) changes at a press | Insufficient evidence | none | no documented mechanism |
| H4 | State-machine or timing defect in the confirmation loop | Contradicted | — | §5–6: only an invalid sample produces the observed display; emulation with a stable register confirms correctly |
| H5 | Autonomous PMIC power-off or reset caused by a short press | Insufficient evidence (not supported) | black screen | no documented short-press action in S1; the reset needs ~8 s; the invalid sample shows the software saw an anomaly first. Cannot be excluded physically: the new image distinguishes it (black without a red or orange screen) |
| H6 | A single transient invalid sample, then normal samples | Contradicted | — | the stage would have re-armed and kept running (tested) |
| H7 | Timer failure path | Contradicted | — | a timer failure does not increment "invalid"; the timer was verified and advancing |
| H8 | CPU exception / crash | Contradicted | — | the fault path shows a red "RECOVERY STAGE FAILED" screen and halts with the display on, not black |

H1 implies more. While the key was still held, `power_down()` showed a magenta "POWER-OFF PENDING – RELEASE THE POWER BUTTON" status bar until the release, then the magenta "POWERING OFF" screen. **The original experiment A video may already contain one of these magenta bars in the frames after the yellow arming frames.** A magenta bar there would prove a software-initiated power-down (H1–H3) and rule out H5. It costs nothing to check, and no new physical test is needed for it.

## 10. Identified defects

| ID | Defect | Basis |
|---|---|---|
| D1 | `CTL2_CONFIG = 0x1fff` includes bit 2, a documented hardware-set W1C pending flag | *vendor* + *mainline* (two independent sources) |
| D2 | One combined "invalid" counter, and the counter line was redrawn only on a state, key or second change: the screen could not show how many samples failed, or why | code review (§5) |
| D3 | The Part 3 emulation PMIC model held `SYS_CTL2` constant except bit 15, so a latching status bit could not be exercised | `emulate.py` `KeyPmic` |

## 11. Corrections

**C1 — mask (D1).** `CTL2_CONFIG 0x1fff → 0x1ffb`. New `CTL2_PENDING = 0x6004` (bits 14, 13, 2), reported but never used for a decision. `_Static_assert`s require key, pending and configuration masks to be disjoint and to cover all 16 bits.

* *Before:* any change of bits 0–12 (including bit 2) is a configuration change.
* *After:* any change of bits 0, 1 and 3–12 is still a configuration change. Bits 2/13/14 are status. The key is still bit 15 only.
* *Hardware assumption:* the documented ATC2603C semantics apply to the fitted PMIC (identified as `SADDR 0x00ca`, the loader's own check).
* *Failure modes:* if bit 2 is not the cause, behaviour is unchanged from the tested image for every other bit, and the new diagnostics name the real one. No unsafe acceptance is introduced: acceptance still needs a successful read, an unchanged configuration (12 bits) and a fresh, armed, bounded press of bit 15.
* *Not changed:* `INVALID_LIMIT` (5), fresh-release requirement (1 s), press bounds, deadline, PMIC identity check, read-status rule, power-down gates, writes and single attempt. No PMIC write was added; `SYS_CTL2` is never written.

**C2 — diagnostics (D2), `rcv-diag-1`.**

* **Sample ring:** 256 × 28-byte entries in stage `.bss` (`key_ring`, `0x00800000..`, RAM only, ≈ 5.3 s of history), index masked by `RING_N − 1`. Each entry holds: sequence, raw T0, window ms, read status, raw `SYS_CTL2`, reference, masked value, difference, pending bits, flags (read ok / valid / raw key bit / reference set / accepted key), state before / after, consecutive-invalid count and classification. No extra PMIC read was added for diagnostics.
* **Classes:** bus unavailable, identity not established, read failure (with the `ST_*` code), configuration change (with the bit mask), timer stopped, timer jumped, deadline expired, press too short, press too long, accepted, iteration cap. Out-of-range values print as "UNKNOWN".
* **Live screen:** row 24 shows `samples / bounces / too long / invalid = read err + cfg chg`. Row 25 shows the last raw `CTL2`, read status, key level, reference, difference, pending bits and the run "n/5" (orange when not clean). These two rows are redrawn on any change of a counter, the raw value or the read status (two text rows only). The countdown is drawn as before.
* **Input failure** (classes 1–4): the loop has already returned, so confirmation is over and nothing can re-arm. A red "INPUT FAILURE" screen shows the reason, last status, last good value, reference, difference, counters, pending bits and the last 16 samples. It stays for **3 s** (`tb_wait`, which samples T0 only, has its own iteration cap and ends at once if T0 stops), then the unchanged `power_down()` runs once. **Timer failure:** the same screen, no hold (the time base is the failed component), immediate power-down as before. **Deadline:** unchanged, immediate.
* **INERT HALT:** adds the press duration and samples, `CTL2` at press and at release, pending bits at start and rising, error counters, how many samples the tested mask would have rejected, and the last 5 samples.
* **Identity on screen:** "diagnostics rcv-diag-1" and the new recovery build. The uImage name is `ATM7039S R <recovery build>`.

**C3 — emulation model (D3).** `emulate.py` `pending_model`: `'atc2603c'` (bit 2 at a press start after power-on, bit 14 at a short release, bit 13 after `long_press_ms`), `'atc2603c-kdwn-only'`, optional latch delay, plus `ctl2_invalid_bits` and RAM `pokes` for corruption tests. It is declared from source, not observed. The emulator also returns the ring and summary by symbol.

**Optical (QR) export:** evaluated and deferred. Profile R does not link `export.c`. Adding it would add the encoder, a multi-second display loop and a new dependency to the qualification image. A readable diagnostic screen plus video answers the open question. Recorded as optional.

**Alternative inputs (gamepad matrix):** not pursued. Correct interpretation of the existing register explains the failure, and the matrix needs pin-mux/GPIO writes outside the allowlist (Part 3 finding unchanged).

## 12. Verification

| Check | Result |
|---|---|
| Tested image rebuilt from history, identical to `2d211b0a…` | PASS (local; CI) |
| Tested image + `atc2603c` model, brief press | power-off; 5 invalid samples from the first press read (`0xa684`); **reproduces experiment A** |
| Tested image + Part 3 model, brief press | INERT HALT (why Part 3 missed it) |
| Tested image, no press | power-off at 15 s (matches the control) |
| Corrected image, brief press, under the None / `atc2603c` / kdwn-only / delayed-latch / short-long-threshold models | INERT HALT; `pending_rose & 4` with pending models; tested-mask rejects > 0 |
| `tests/test_part4_recovery_confirmation.py` (25 emulation scenarios + 5 static checks) | every §12.2 control: stable release to expiry with ring wraparound; valid press (R and L0 handoff); held at start; press before arming; too short; bounce; too long; single / multiple read failures; single / persistent / transient configuration change (bits 0, 7, 9, 12); pending-only changes not failures; change during a press; invalid before the deadline; release at the deadline boundary; stopped timer; timer jump; timer stopping during the hold; diagnostic screen generation; corrupted ring count, ring entries and summary; re-entry after a modelled reset with pending bits latched and the key held; bus and identity failures; ring placement |
| Side effects (every emulated run) | only the three termination writes, in order, at most once; never `SYS_CTL2`; RAM / device / framebuffer accesses inside the enforced allowlists; no handoff from R |
| `tests/test_part3_recovery.py` (Part 3 suite) | unchanged, passes |
| Static build checks (single MCR = VBAR, I2C writes only from the transport, memory bounds) | PASS for R, L0, L1, L2 |
| Operator workflow (`tests/test_part4_operator.py`, `test_part3_operator.py`) | PASS (Linux; Windows in CI) |
| Part 2 reference build | unchanged inputs; CI `check-reference` |
| Firmware-backed validation (original Koriki U-Boot, PR #10 models), all Part 3 cases rebuilt with the new stage (`p3-7190b7ffa9180`) | **9/9 PASS** ([evidence](../evidence/linux/part4-firmware-validation.json)): R confirmed → inert halt, R timeout under both PMIC models (no write / exactly the three writes), L0/L1 to `init_IRQ`, L0 equivalence identical to the direct boot, corrupted kernel refused, L2 to the declared S0 model boundary |
| Firmware-backed run of the exact approval-target uImage `49f113eb…` (R cases) | **4/4 PASS** (direct boot + R confirmed / timeout under both PMIC models) |
| Part 2 reference rebuilt locally | identical to the committed reference |

## 13. Build identities

| Item | Value |
|---|---|
| Package | `rq-91293d36db673` (`build/recovery-qualification`, CI artifact **atm7039s-recovery-qualification**) |
| Recovery build | `r3-4fab1e8c876d1`, diagnostics `rcv-diag-1` |
| Stage R | 48 376 bytes, SHA-256 `918e7cdb0a6f9dcb66b71f8707ea884886469249c24de6bfad6bd3de12505f38` |
| **uImage (approval target)** | **48 440 bytes, SHA-256 `49f113eb15018fb1c965122c51e6677ad493d544f5e4b2e562e05df11c7afeda`** |
| Toolchain | Ubuntu clang 18.1.3 (1ubuntu1), Ubuntu LLD 18.1.3; flags as Part 3 (`build.py CFLAGS`) |
| Reproducibility | two clean builds identical (local and in CI); CI and local identical |
| Approval request | [baremetal/recovery/approval-request-rq.json](../baremetal/recovery/approval-request-rq.json), **inactive**; `approvals.json` empty |
| Linux profiles L0/L1/L2 | rebuilt in CI with the new stage (shared code); **not approved**; no change to kernel, DTB or initramfs |

## 14. Remaining uncertainties

* H1 is not physically confirmed: bit 2 latching with its interrupt enable clear is undocumented.
* H2 and H5 are not excluded physically. The new image separates them: a red screen with "read failure" means H2, a black screen without a red or orange screen means H5 or an unknown cause.
* The 3 s hold assumes T0 runs at the nominal 24 MHz (unmeasured). A slower clock lengthens it proportionally; it stays bounded by `tb_wait`'s iteration cap.
* Bit 13 and 14 latch instants in the emulation model are assumptions; neither bit affects any decision.
* The long-press reset re-entry (PB-1) remains physically unqualified.

## 15. Next physical experiment

[PHYSICAL-TEST-GUIDE.md](../baremetal/recovery/PHYSICAL-TEST-GUIDE.md): preparation with `ATM7039S-BareMetal.cmd` options 6 (approve the exact hash) and 7 (prepare). Phase A no-input control, Phase B one brief press (the decisive question), Phase C long-press recovery only after INERT HALT, Phase D restore. Before any new test, check the experiment A video for a magenta status bar after the yellow arming frames (§8–9).

## 16. Qualification status

| Capability | Status |
|---|---|
| Original U-Boot loads the composite recovery image | Physically demonstrated (r3-072b7b9f1b82a) |
| Recovery stage execution, framebuffer, advancing countdown | Physically demonstrated |
| PMIC polling during an undisturbed countdown | Physically demonstrated (698 samples) |
| Default automatic shutdown | Physically demonstrated |
| Reliable operator confirmation | **Failed** (experiment A); cause H1 supported, unconfirmed; corrected image not yet tested |
| Entry into INERT HALT | Not demonstrated |
| Long-press reset from INERT HALT | Not demonstrated |
| Complete recovery qualification | Incomplete |
| PB-1 | Unresolved |
| Modern Linux physical execution | Not attempted |
