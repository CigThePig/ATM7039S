# Bare-metal test suite: operator and developer guide

**Status: offline-verified only (build with diag-2's static checks, isolated emulation, optical round trip). It has not run on hardware. Any physical run needs a separate owner decision.** Design and rationale: [reports/bare-metal-test-suite.md](../../reports/bare-metal-test-suite.md).

The suite is one reviewed program that holds several independent tests. A **plan** chooses which tests run, in which order, with which settings, and how the run ends. The plan is written into a reserved slot of the program file when the card is prepared, so a new plan needs no new program and no new review of the program. Each test's results are kept separately; if a test raises a recoverable CPU exception, the runner records it and can continue. A hung bus or a power loss can still end the session. All results leave the handheld the same way as diag-2's: QR codes filmed with a phone.

What changes compared with diag-2:

| Before (diag-2) | Now (suite) |
|---|---|
| One program = one experiment | One program, many tests, chosen per session by a plan |
| New experiment = new build, new review, new image hash | New plan = a few lines of JSON, checked by the tool and again by the handheld |
| Restore the card between sessions | `prepare` can switch from one plan to the next directly; restore once at the end |
| A crash ends the run | A recoverable exception marks the test CRASHED. A crash during a PMIC transfer blocks subsequent PMIC access |
| One QR export at the end (plus checkpoint A) | Optional QR checkpoint after any test, so a later hang loses nothing earlier |
| No input | Optional on-screen menu driven by two buttons (once `input-survey` has found them) |
| One boot | Tests can span two boots (`dram-retention`) |

## Tests

| # | Test | What it answers | Access | Time |
|---|---|---|---|---|
| 1 | `handoff` | Linux-entry registers, CP15, final device tree, kinfo, SRAM loader data (as inherited; snapshot taken before anything changes) | read only | seconds |
| 2 | `capture` | Any subset of the diag-2 register inventory (`sections`), with diag-2's rules; all sections = the diag-2 capture | read only (+ PMIC reads, full profile) | seconds to ~1 min |
| 3 | `timer-rate` | Global timer and TWD clock relative to T0, plus a filmed stopwatch for T0's absolute rate (Linux DT `clock-frequency`) | read only | `seconds` + 5 s |
| 4 | `input-survey` | Which GPIO bit each button changes (Linux `gpio-keys`, suite menu keys). Interactive: hold each button the screen names | read only | ~5 s per button |
| 5 | `dram-retention` | Does DRAM survive a restart? (pstore/ramoops viability; boot-to-boot state) Two boots | writes 64 KiB of ordinary RAM at `0x0c000000` | seconds per boot |

The registry with every parameter and result key is [tests.json](tests.json) (generated from [registry.py](registry.py)).

## Committed plans

`python baremetal/card.py plans` lists them. Files: [plans/](plans/).

| Plan | Tests | Ends with |
|---|---|---|
| `quick-check-readonly` | handoff, timer-rate 20 s, capture of cmu/timers/gpio/pinmux | halt |
| `quick-check` | handoff, timer-rate 20 s, capture of cmu/timers/gpio/pinmux | power-off |
| `input-survey` | handoff, input-survey (all 17 buttons, 3 s each) | power-off |
| `dram-retention` | dram-retention (first boot offers a 60 s restart window) | power-off |
| `full-diag` | diag-2 equivalent: handoff, capture stage A, **QR checkpoint**, capture stage B + PMIC, then timer-rate 30 s | power-off |
| `session-all` | handoff, timers, survey and full capture in one boot; QR checkpoint before full capture | power-off |

### Writing a plan

```json
{"name": "my-session", "end": "poweroff",
 "entries": [{"test": "handoff"},
             {"test": "capture", "params": {"sections": ["dram", "display"]}, "checkpoint": true},
             {"test": "timer-rate", "params": {"seconds": 60}}]}
```

* `end`: `poweroff` (the reviewed diag-2 PMIC power-down, full profile only) or `halt` (device stays on).
* `checkpoint_each`, or `"checkpoint": true` on one entry: one QR cycle right after that test. Each checkpoint re-exports all results so far (about as long as diag-2's checkpoint A, since QR encoding is slow with caches off), so place them before tests that might hang rather than everywhere.
* `menu` (optional): `{"next": "C5", "select": "C7", "active": "low", "idle_timeout_s": 300, "next_label": "DOWN", "select_label": "A"}`. Keys are GPIO bank+bit **as found by `input-survey`**; no key mapping is known before that test has run on hardware. The menu lists the plan's tests plus "run all not yet run" and "finish". A plan entry can run once per boot. If nothing is pressed for `idle_timeout_s`, the session finishes (export, then the end action). If the keys cannot be read, the plan runs in order.

Check a plan without a card: `python baremetal/suite/plan.py show my-plan.json`.

## Session workflow (Windows)

The same tool and safeguards as diag-2 (spare Koriki v1.0 card only; card identification, typed drive letter, catalogue hashes, read-only raw check, verified backup). Download **`bare-metal-suite`** from the pull request's Actions run into Downloads as `bare-metal-suite.zip`.

1. `ATM7039S-BareMetal.cmd`, option **8**: pick a plan (or type the path of your own plan file). The tool prints the plan, then prepares the card as usual. Only `/uImage` is changed.
2. Run the handheld exactly as for diag-2 (TF1, no cable, TF2 empty, phone filming the whole screen). The start screen lists the plan; each test shows its own status; the results pages and QR codes come at the end.
3. Next session with another plan: option **8** again; no restore needed in between (the tool checks that the card holds a recognised diag-2, fb-diag or suite image and that the original is backed up on this computer). A card holding a PR #12 part 3 image (recovery stage or L0 package) must be restored first.
4. At the end: option **2** (restore) and option **4** (decode the media). Keep the media from both boots in the same folder for a retention trial. Option 4 recognises suite results and keeps each verified boot in `ATM7039S-suite-results-<time>.zip`. If the media folder also contains other diagnostics, use `ATM7039S-BareMetal.cmd collect --suite-results`.

Stop conditions, shutdown-failure recovery and the "confirm it was off" step are those of the [diag-2 guide](../diag/README.md) §3–§4. Additional suite-specific points:

* **input-survey:** never press or hold POWER. Hold each named button until the bar is full, then release. A button nobody pressed simply shows `none`.
* **dram-retention:** use the dedicated automatic full-profile plan. Each preparation assigns a fresh trial identifier. The runtime checks the reviewed 256 MiB memory handoff and the incoming MMU and data-cache state before touching the test region. After writing a pattern and verifying immediate readback, it exports its result and shows **OPTIONAL RESTART WINDOW**. For an approved trial, film both boots and hold POWER as described in the window. The second boot reports how many test words survived if its trial header is intact. If it reports no current-trial pattern again, let it power off. The header was unavailable after the observed restart, so the surviving byte count is unknown. The result applies to this RAM range and boot path only.
* A **halt** plan leaves the handheld on. Holding POWER ~10 s restarts it and runs the same plan again; to stop, remove the card while the halt screen is shown, then hold POWER (as in the diag-2 guide).

## Developer notes

```sh
python baremetal/suite/registry.py              # tests.json is current
python baremetal/suite/build.py                 # both profiles; compares baremetal/suite/manifest.json (clang 18)
python baremetal/suite/emulate.py --plan quick-check --snapshots out-screens
python baremetal/suite/emulate.py --plan input-survey --press-survey
python -m unittest tests.test_baremetal_suite -v
```

Adding a test: declare it in `registry.py` (next number, classes, parameters with bounds, RAM regions, record keys), write `t_<name>.c` with `int test_<name>(const u32 *p)` using `rec()`, `rec_blob()`, `meas_read()`, `test_line()` and `test_summary()`, add it to `FN[]` in `main.c` and to `SUITE_C` in `build.py`, extend `result_format.interpret()` if a derived value helps, add emulation tests, then `registry.py --write` and `build.py --write-manifest`. Hardware may only be named through the diag-2 inventory; a test that needs a new register needs an inventory change (and that changes diag-2's generated header, so review it as such). Plans are data: they never need a rebuild.

Result format: [result_format.py](result_format.py) (A7S1 over diag-2's unchanged optical frame protocol). Image composition and recognition: [image.py](image.py).
