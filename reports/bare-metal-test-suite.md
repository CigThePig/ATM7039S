# Bare-metal test suite: many tests per physical session (PR #11 follow-up)

**Status: implemented and offline-verified; not run on hardware. Secondary route:** for questions Linux can reach, the [L0-BENCH Linux test bench](../linux/part3/bench/README.md) is the main way to run several tests in one session (§7). This suite stays for questions about the state before any kernel runs, or for when Linux does not boot. Operator and developer guide: [baremetal/suite/README.md](../baremetal/suite/README.md). Nothing here is a physical observation, and nothing here authorizes a physical run: each session needs the owner's decision on a described plan.

## 1. Problem and decision

Each physical session so far answered one question: a new question meant a new payload, a new build identity, a new review, a prepare/run/restore cycle and a new evidence package. That is slow for the owner and makes the next Linux bring-up questions (timer rates, button map, pstore viability, targeted register re-checks) expensive.

Two directions were considered:

| Option | Assessment |
|---|---|
| **A. Test rig for the modern Linux port** (one kernel + initramfs boot running many checks) | Assessed against `main`, which has no kernel, board DT or initramfs, so a rig would have had nothing to drive. **That premise does not hold on this branch:** Linux 6.12 physically booted to userspace in [OBS-007](../baremetal/physical/2026-12-03-linux-L0/README.md), and the L0 trials (DEV, INPUT, INPUT-GFX, UI, GAMEPAD, TF1) each ship as a separate approval-gated four-file package: the same one-question-per-session pattern. A Linux-side multi-trial harness is therefore viable here; it is now implemented as L0-BENCH (see §7). |
| **B. Upgrade the bare-metal framework** | Builds on the physically demonstrated stock chain → our code at `0x8000` (framebuffer, QR export, reviewed power-off). Reads the state U-Boot hands over, before any kernel changes it, and works when Linux does not boot. **Implemented here.** |

## 2. What was built

`baremetal/suite/` is a runner plus tests on top of the **unchanged** diag-2 runtime. It compiles diag-2's entry stub, vectors and probe region, console, time base, FDT validator, PMIC access and optical export as they are (diag-2's committed identity still reproduces; a test checks it), and names hardware only through the reviewed diag-2 inventory.

* **Registry** ([registry.py](../baremetal/suite/registry.py) → [tests.json](../baremetal/suite/tests.json)): stable test numbers, access classes, parameters with bounds, declared RAM regions and the meaning of every result key.
* **Plans** ([plan.py](../baremetal/suite/plan.py)): JSON → a 2 KiB CRC-protected block. The build reserves a zero-filled **plan slot** as the last bytes of the image; the operator tool copies the reviewed image, writes the plan into the slot only and recomputes the uImage checksum ([image.py](../baremetal/suite/image.py)). The tool accepts a card image only if every byte outside the slot equals the reviewed payload; the runtime re-validates the block (magic, version, CRC, registry tag, test numbers, parameter bounds, end action allowed for the profile) and runs nothing from an invalid plan. Different plans therefore need no rebuild and no new program review. U-Boot sees an ordinary legacy kernel image, as before (same load/entry `0x8000`, single-file swap of `/uImage`).
* **Selection:** in order (auto), or an on-screen **menu** driven by two GPIO buttons named in the plan. The menu reads only the GPIO data registers already in the inventory; it becomes usable once `input-survey` has identified the buttons on hardware. Unreadable keys fall back to auto; an idle timeout finishes the session.
* **Isolation:** each test gets its own result section. An exception outside the probe region during a test (start.S's fatal path) is recorded as CRASHED with kind, PC and SPSR; `suite_resume` resets the abort/undefined stacks and returns to the runner, which continues with the next test. A hung bus cannot be recovered; the screen always names the running test, and optional per-test QR checkpoints preserve earlier results.
* **Results** ([result_format.py](../baremetal/suite/result_format.py)): container A7S1 (header, per-test sections with verdict, timing, parameters, crash data, records and blobs, SHA-256 trailer) carried by diag-2's unchanged optical frame protocol. Checkpoints are numbered `0x100 + n` (after test *n*) and `0xffff` (final) so they cannot be confused with diag-2's 0/1. For each boot, the decoder prefers the final export, otherwise the checkpoint with the most completed entries from the same boot. `card.py collect` recognises suite results.
* **Boot scenarios:** a test can request a restart window after the final export. `dram-retention` uses this for a two-boot experiment: the same card and plan behave differently on the second boot because the test finds its own pattern in DRAM. The first boot offers the window only after successful write and readback and a final export. A fresh trial identifier prevents a previous preparation from being counted as this trial. The automatic retention plan runs alone.
* **Operator tool:** option 8 / `card.py prepare --payload suite-full --plan NAME`; `prepare` may now replace a recognised diag-2, fb-diag or suite image directly (backup of the original required), so consecutive sessions need one restore at the end, not one per session. A card holding a part 3 image (recovery stage or L0 package) must still be restored first. All diag-2 safeguards are unchanged.

## 3. Tests in this edition

| Test | Engineering question | Linux bring-up use |
|---|---|---|
| `handoff` | Entry state as inherited (same rows as diag-2) | Re-checks the handoff in any session at no cost |
| `capture` | Any subset of the diag-2 inventory | Targeted re-check of one subsystem after a model change |
| `timer-rate` | Global timer / TWD clock relative to T0; T0's absolute rate from a filmed stopwatch | `clock-frequency` of `arm,cortex-a9-global-timer`/`twd-timer`; checks T0's assumed 24 MHz ([diag-2 §7](bare-metal-diagnostic-runtime.md#7-framebuffer-console)) |
| `input-survey` | Button → GPIO bit map | `gpio-keys` node; suite menu keys |
| `dram-retention` | Does a 64 KiB DRAM pattern survive the PMIC long-press restart (or a power cycle) through the stock loader? | Readiness §6.1(b): pstore/ramoops viability |

## 4. New operations and their risk (plain language)

| Operation | What could go wrong | Assessment |
|---|---|---|
| Reading GPIO, timer, clock registers (all tests) | Same reads as diag-2 (physically exercised on 2026-12-01), now repeated more often | No new class of access. |
| Writing 64 KiB of ordinary RAM at `0x0c000000` (`dram-retention`, class R1) | Overwriting memory something still uses | That range lies above every stock load address and below U-Boot's reservation; nothing in the reconstructed chain owns it after the handoff. RAM content is lost at power-off anyway. No storage, no device register is written. The emulator enforces the declared region. The payload verifies the reviewed memory handoff before access. A missing trial header leaves the surviving byte count unknown. This experiment covers only the selected range and boot path. |
| Holding POWER ~10 s in the restart window | The device restarts | This is the PMIC hardware reset observed to restart the device in the first session. Recovery afterwards: the same card boots the same plan, which ends with the reviewed power-off. |
| Button presses during `input-survey` / the menu | Holding POWER by mistake (~8 s → reset) | POWER is never prompted or used as a menu key; a reset is the same recoverable restart as above. |
| Power-off at the end | Shutdown fails | Same three reviewed PMIC writes and the same preconditions as diag-2, but executed by new runner code: **offline-verified only**. diag-2's shutdown-failure recovery applies. |

No clock, voltage, DRAM-timing, regulator, storage or other new hardware write is introduced. Personal-safety stop conditions are diag-2's.

## 5. Offline verification

| Check | Kind | Result |
|---|---|---|
| Both profiles build with clang 18; every diag-2 static check passes (only CP15 write = VBAR; MRCs only generated stubs/fault handlers; no FP/SVC/SMC/Monitor; readonly has no `i2c_write32` call); plan slot is the last 2048 bytes and zero; identity = [manifest.json](../baremetal/suite/manifest.json) | static | pass |
| diag-2's committed identity still reproduces (shared sources unchanged) | static | pass |
| Auto plan (full): handoff, timer-rate, capture with PMIC → power-off by exactly the termination writes; every verdict PASS; zero emulator violations | emulated payload, synthetic scenario | pass |
| Readonly plan: no I2C access, halt | emulated | pass |
| Undefined instruction injected at the start of `test_timer_rate`: CRASHED with kind/PC, next test runs | emulated, fault injection | pass |
| `input-survey` with a simulated operator: each held button found at its synthetic GPIO bit; an un-pressed button reported `none` | emulated | pass |
| Menu with a simulated operator: the chosen tests run in the chosen order; idle timeout finishes | emulated | pass |
| `dram-retention` over two emulated boots: first boot finds no pattern and offers the window; second boot with an injected bit flip reports 511/512 words intact | emulated | pass |
| Corrupted plan block: no test runs, rejection code recorded, results still exported | emulated | pass |
| Optical round trip with per-test checkpoints: emulated screens → zxing → byte-identical A7S1; labels final / after-test-n | host tooling | pass |
| Operator tool on a simulated card: prepare with plan A, switch to plan B without restore, restore; invalid plan and unknown uImage write nothing | host tooling | pass |

`tests/test_baremetal_suite.py` holds these checks; CI job `baremetal-suite` builds with the pinned toolchain, emulates the committed plans, repeats the optical round trip and publishes the `bare-metal-suite` artifact. The synthetic scenario is invented data; emulation is not an ATM7039S model.

**Not done (deferred, with reason):** a firmware-backed U-Boot acceptance replay of the suite image (`uboot_accept.py`/`handoff.py` need local firmware inputs not present in this environment). The suite image is the same class of file diag-2's accepted image is (legacy kernel, load = entry = `0x8000`, 84.5 KiB), so acceptance is expected but not re-demonstrated. No physical run.

## 6. Suggested first physical session (owner decision)

`quick-check` (read-only tests, reviewed power-off), then `input-survey` without a restore in between. Together they give the timer clocks, the button map and a handoff re-check, and the second one enables the menu for later sessions. `dram-retention` is the natural third. Each is about 5–10 minutes on the handheld.

## 7. Relation to the PR #12 Linux trials

The suite does not replace the L0 packages; it covers the state before Linux. Two points of contact:

* `input-survey` reads the GPIO data and input-enable registers of all five banks in the state U-Boot hands over, which is also the state L0 inherits. The [PR #13 controller analysis](https://github.com/CigThePig/ATM7039S/pull/13) leaves two explanations for the five held L0-GAMEPAD controls (alternate wiring, or the inherited state holding the A pads low); a survey that records the A14–A20 and C7–C9/C20/C21 bits while each control is held would help separate them. This is a suggestion, not a validated prediction.
* Option A is implemented as [L0-BENCH](../linux/part3/bench/README.md): one L0 package whose menu runs the controller wiring survey (all 22 Koriki rows, so the A14–A20 versus C7–C9/C20/C21 question is answered directly under Linux), the Koriki selection rule and the three pre-registered SD read variants, with one results screen. It answers the open PR #13 questions in one boot. Use the suite for questions about the pre-kernel state.
