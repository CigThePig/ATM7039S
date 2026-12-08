# December 6 retrospective: gamepad and TF1

Two PR #12 trials failed in ways that the PR #13 checks did not anticipate: `p3-gamepad-167b8321cd0ed` (12/17 controls; Start, Select, Menu and both volume buttons held with 0/0 events) and `p3-tf1-937fad1fdd24d` (`TF1 RESULT FAIL sector SHA-256 CMD17 (-74)` after discovery, SCR, both SD2 IRQs and both DMA0 completions passed). This page asks what we could have known before the trials, what the computational checks actually tested, and what changes. The failing implementations stay unchanged in PR #12 as controls. [Physical results](https://github.com/CigThePig/ATM7039S/pull/12) · [Gamepad evidence](evidence/gamepad-layouts.json) · [TF1 evidence](evidence/tf1-datapath.json)

Labels used below: **physical** (owner observation or capture), **source** (pinned binary or source), **executed** (original instructions run under a model), **synthetic** (a fixture or model supplies the behaviour), **assumption**, **fitted** (written after the result).

## Findings at a glance

| | Gamepad | TF1 |
| --- | --- | --- |
| Predictable from pre-test evidence? | **Yes, as a category.** Running the original Koriki poll against both wirings from its own 22-row table predicts exactly "five shared controls held, twelve work" for the alternate wiring. The candidate fails under that hypothesis and the original driver does not. The fixture could not notice. | **The category, and the risk, but not the parameter.** It was predictable that the pre-digest checks and the 14-scenario fixture could not detect any data-path fault. The trial could only report pass/fail. It touched registers and a transfer order that the original firmware never used: U-Boot never follows the 8-byte SCR read directly with `CMD17`, and the replay already contained that sequence. "Leading residue from SCR" was a pre-test hypothesis at the wrong size. |
| Reproduced after the result? | Yes. One pre-test hypothesis reproduces the photograph exactly. A fitted alternative (only L0 holds the five A pads low) also fits. | **Yes, fitted.** The photographed digest equals SHA-256 of the 8 SCR bytes, 120 zero bytes and the first 384 bytes of LBA 4097. The *family* "leading residue from the SCR transfer" was a pre-test hypothesis. Its size (128 bytes, not 8) and zero fill were found afterwards by a parameter sweep. |
| Unexplained | Wiring versus L0-only pad state, unless "Koriki works normally" includes those five buttons (an **assumption** to confirm with the owner). | The mechanism: why a 128-byte unit survives the SCR transfer, and what clears it in U-Boot. |
| Cheapest next observation | Two read-only GPIO DAT reads under Koriki (SR-030 review), or bit C21 while Start is held. | No more existing evidence separates the mechanisms. The next TF1 package can test the pre-registered digests below. |

## Case A: OpenOyster gamepad

**Pre-test knowledge, reconstructed**

| Class | Item |
| --- | --- |
| Physical | D-pad on C22–C25 worked (two trials). OBS-001 and AB04 show Koriki's `gpio_keys_polled` loaded on this unit. OBS-001 `allenS500=1` and OBS-003 GPIO C bit 6 read high: this unit has the strap-high board variant. |
| Source | The 22-row table includes five alternate GPIOs for exactly Start, Select, Menu, Vol+ and Vol−. The earlier Batocera module has only the 17 primary rows. In stock 230309+, the strap-high variant switches LED and earphone-detect GPIOs (BOOT-011). Koriki requests **all 22 rows as inputs** at probe (`.text+0x2f0..0x33c`, 22 buttons, `GPIOF_IN`). |
| Recognized uncertainty | "Which group this handheld actually uses remains unmeasured" ([gamepad.md](gamepad.md)). It was recorded but not converted into a test scenario or a discriminating observation. |
| Assumption | The primary layout applies. Enabling the alternate pads is "inappropriate for the first trial". That judgment did not account for Koriki enabling them as inputs on every boot of this unit. |
| Synthetic | PR #12 fixtures: linked GPIO callbacks against synthetic registers, the 17-row DT against the table, and QEMU evdev/pixel checks driven by the same table. Every check agreed because every check used the primary layout. |
| Unrecognized | Koriki's selection rule encodes the vendor's electrical expectation that an **unwired group reads asserted**. That predicts "held", not "unresponsive". |

**Executed original logic.** [`gamepad_layouts.py`](gamepad_layouts.py) runs the pinned module's `gpio_keys_polled_poll` (`.text+0x580..0xad0`) in Unicorn and answers only `__gpio_get_value` and `input_event`. Recovered rule: before deciding, each poll checks whether A16, A20 and A19 (Menu, Vol+ and Vol−) all read 0. If so, it suppresses the A group (rows 8, 9 and 14–16). Otherwise, if C7, C8 and C9 all read 0, it suppresses the alternate group (rows 17–21). Otherwise it waits with both groups live. When it decides, it releases codes 315–318 and latches `switched`. An independent Python re-implementation agrees with the ARM routine in every scenario and on all 1,024 first-poll states of the ten shared pads. Model mutation testing killed all four rule mutants. The priority-swap mutant survived until a "Menu/volume held at power-on" scenario was added. The mutation test found a real gap in the scenario generator.

| Hypothesis (stage) | PR #12 candidate | Original Koriki | Koriki-rule candidate |
| --- | --- | --- | --- |
| primary wiring, unwired pads high / low / noisy (pre) | 17/17 | 17/17 | 17/17 |
| alternate wiring, unwired A pads high (pre) | 12, five never asserted | 17/17 | 17/17 |
| **alternate wiring, unwired A pads low (pre)** | **12, five held** = photograph | 17/17 | 17/17 |
| alternate wiring, Menu/volume held at power-on (pre, from mutation testing) | 12, five held | 17/17 | 17/17 |
| primary wiring, A pads stuck low everywhere, for example missing bias (pre) | 12, five held | 12; Koriki would also lose them | 12 |
| primary wiring, A pads low only under L0 inherited state (fitted) | 12, five held | 17/17 | 12 |

Physical consistency: the alternate-wiring pre-test hypothesis and the fitted L0-only hypothesis both match. The bias fault fits the photograph only if the owner's Koriki use does not depend on the five buttons. The vendor pad table gives these five ETH pads no pull-up control (A17 has only a pull-down), and upstream Owl GPIO input overrides the RMII mux (the A pads are on mux 0 in OBS-003). Neither point separates the two survivors.

**Verdict.** Agreement between the recovered table and the implementation established only that the implementation read the table correctly. The original driver's behaviour told us something the table could not: it supports two wirings and expects the unused one to read asserted. A behavioural comparison against the original driver would have flagged the risk before the trial (`pre_test_risks`: candidate fails, original survives, fixture blind). With that, the first trial could have used the Koriki rule, which passes every scenario, or carried a discriminating read. That would plausibly have saved one owner iteration if the wiring hypothesis is correct.

## Case B: TF1 CMD17

**What the computational checks actually tested**

| Check | Mechanism exercised | What supplied the outcome |
| --- | --- | --- |
| 14 linked-ARM scenarios (PR #12 `verify_tf1.py`) | Driver control flow, error paths, register values the fixture asserts | The fixture writes the oracle sector into the buffer whenever its register assertions pass. It does not depend on BSEL, `0x28`, `INT_CTL`, the SD_CTL delay/timeout fields, bus width or clock. **Negative controls inject wrong bytes, so they test the digest comparison, not the data path.** |
| Firmware replay | Original U-Boot SD2/DMA writes through checkpoint I | SD2 card and DMA completions are modeled (16 synthetic completions) |
| Driver pre-digest checks | Poison change and tail, SCR structure | A buffer with **one written byte** passes both. Because poison `0xa5` has bit 0 set, an SCR transfer that writes only byte 0 still passes `buffer[1] & 1`. |

**Register differential** (candidate CMD17 programming from `tf1-test.c` at `6f5f2ff`, against original U-Boot writes in the [replay witness](evidence/sd2-fifo-replay.json)):

- The candidate writes five registers outside the original setup snapshots at the first data, CMD17 and CMD18 transfer starts. They are SD_STATE (W1C and TEIE, IRQ-driven completion instead of polling), DMA `INT_CTL`, both strides and **channel offset `0x28`**. The candidate calls `0x28` PAUSE, following upstream `owl-dma.c`, which maps S500 to the S900 layout. Vendor U-Boot (`owl_dma.h`) and the vendor kernel (`owl_hdmac_regs.h`) call it **ACP_ATTRIBUTE** and pause through START bit 31. OBS-003 did not capture `0x1c`, `0x20` or `0x28`. The fixture accepts any value at `0x28`. The snapshots omit intermediate writes. A [follow-up replay that recorded all guest stores](#five-register-write-replay) found zero writes to each of the five registers within the observed U-Boot window.
- **Configuration not seen in the original firmware's recorded first transfers:** a 512-byte DMA read in 1-bit mode. U-Boot's 8-byte SCR read is 1-bit; its CMD17 and CMD18 are 4-bit (`SD_EN=0x4c1`, delays `0x88`).
- The stride argument weakens one hypothesis. The replay found no stride writes before checkpoint I, while the model completed reads of 1 and 256 blocks with the same MODE. This narrows the software sequence under the model. Inherited stride values and the effects of writing zero on physical hardware remain open.

**Mechanism hypotheses** ([`tf1_datapath.py`](tf1_datapath.py) applies the driver's own checks to each transformed payload, with five representative SCR values):

- Refuted by observation: correct transfer (digest), byte reversal in each word and halfword swap (SCR structure), byte frames consuming whole FIFO words (DMA would starve).
- Bus-width garbling fails the SCR check here, and would also fail on the CRC status if RC16ER is valid.
- Refuted by independent reasoning: byte addressing (CCS=1 checked), constant destination (U-Boot stride argument).
- Open, all consistent: adjacent LBA ±1, FIFO word not advancing, partial transfer (8 or 256 bytes), leading residue (8 SCR bytes or one zero word), first 4 or 8 bytes lost, and stale lines. Stale lines are weak because OBS-003 shows PL310 and SCU disabled and the buffer is non-cacheable. The ACP route through `0x28` remains untested.

No plausible model reproduces the failure uniquely from pre-test evidence. The failure category, "the data path can be wrong while every check before the digest passes", was predictable. The trial design converted it into an undiagnosable pass/fail. The PR #13 FIFO study recognized that the emulator ignores BSEL and so cannot qualify the AHB path. The same limitation meant it could not qualify the DMA path either. That generalization was not made.

**Digest catalogue.** Every hypothesis is a concrete byte string. Run `python tf1_datapath.py --image IMG --digest HEX [--scr HEX]`. It searches the hypothesis catalogue, the raw or byte-swapped sectors 0–65535, and a parameter sweep (every shift, truncation and rotation with five fills, lane and bit transforms, and byte windows over LBA 4090–4105). A positive control finds LBA 4098 for its digest. Treat a match as evidence to explain, not proof.

**The December 6 photograph** (**physical**, transcribed December 7). `OCR=c0ff8000 RCA=0001`, `SCR 0285808300000000`, digest `ea1b18b9…6fbdd`, final `CTL=e4ff004f STATE=00041c88 DMA_START=0`. The upload's SHA-256 is `c3f81793…c8b4`. PR #12 records `f601644b…4543` for its TF1 photograph. The upload may be a re-encode; this has not been confirmed.

- None of the 17 catalogue hypotheses matches the digest, and no raw or byte-swapped sector of the whole image matches. The SCR bytes occur nowhere in the image, so the 8-byte 1-bit SCR DMA plausibly worked. `SD_SECURITY=0` is unusual but allowed.
- The sweep (48,566 variants, about 1 s) has exactly one hit: `SCR ‖ 120 zero bytes ‖ LBA4097[0:384]`. Chance agreement of a SHA-256 is negligible, so this also confirms the transcription. Reading: the 8-byte SCR transfer left a 128-byte unit (the SCR padded with zeros) in the controller; CMD17 delivered that unit first, and the last 128 bytes of the sector were not delivered. Final `STATE` has MEMRDY (bit 12) set, where OBS-003 recorded it clear after U-Boot. This is consistent with data still held after the transfer.
- **Original U-Boot never does what TF1 does.** The executed U-Boot sequence (`--firmware`, about 2 min; card and DMA completions modeled) reads `CMD51` (8 bytes, 1-bit), then two `CMD6` 64-byte reads, `CMD55`/`ACMD6`, an `SD_EN` change to 4-bit and `CMD16` before its first `CMD17`. TF1 issues `CMD17` directly after `ACMD51`. Candidate clearing mechanisms, all **hypotheses**: the two 64-byte reads drain exactly one 128-byte unit; a non-data command clears it; or the `SD_EN` write does. The fixture and the FIFO study could not see this because the model completes every transfer with the requested bytes.

Pre-registered digests for the next TF1 package (offline, from the verified image): `CMD17` with no preceding short read `0b74b609…` (correct); unchanged `ACMD51`→`CMD17` `ea1b18b9…` (reproduces December 6); a second `CMD17` right after the December 6 sequence `25f4d70e…786d` (the 128 held bytes first). The full digests are in the [evidence](evidence/tf1-datapath.json).

## Methodological weaknesses

1. **Recognized uncertainties were recorded as prose, not executed as scenarios.** Both cases named their deciding unknown ("which group", "transport/handshake") and then verified only the selected branch.
2. **Static agreement was read as compatibility.** A table, a DT and a fixture derived from the same table agree by construction. The original driver's runtime behaviour was available and more informative.
3. **Fixtures supplied outcomes instead of mechanisms.** The TF1 fixture returns the expected sector whenever its own register assertions pass. Its negative controls test the comparator.
4. **No differential against the original instruction trace.** The replay witness existed. The extra writes and the unused 1-bit 512-byte configuration were visible from it.
5. **Trials lacked diagnostic payloads.** A digest-only result cannot localize a fault, and its printed value was not transcribed.
6. **Oracles were never attacked.** One written byte passes every check before the digest.

7. **Hypothesis catalogues were points, not families.** "Leading residue" was enumerated pre-test at 8 bytes and one word. The 128-byte case was one parameter away. Enumerate each family over its parameter range; it costs seconds.

Not methodological failures: wiring and pad state are physical facts. Without a measurement, the strap evidence only makes the alternate wiring plausible. The behaviour of the SD2 data buffer after a short transfer is undocumented in the sources available here.

## Improved method (now in the [workflow](README.md))

The [`predictive.py`](predictive.py) engine holds competing hypotheses with their stage, executes the candidate, original and fixture models under each, and reports:

- pre-test risks (candidate fails while the original survives, and the fixture is blind);
- consistency with a later observation, with fitted explanations labelled;
- discriminating observations ranked by cost tier (existing evidence → offline computation → read-only session → new trial).

The gamepad and TF1 tools are its first two cases and its regression scenarios.

| Measure | Original method | Improved method |
| --- | --- | --- |
| Undetected assumptions surfaced | 0 | Gamepad: wiring, unwired-pad level, Koriki enables all 22. TF1: `0x28` identity, 5 unexercised writes, 1-bit 512-byte configuration, weak pre-digest oracle |
| Plausible failure modes enumerated | 1 per case (the selected branch) | 9 gamepad scenarios, 17 TF1 mechanisms |
| Physical result reproduced | No | Gamepad yes (pre-test hypothesis); TF1 yes, byte-exact but fitted (pre-test family, post-observation parameter) |
| Competing explanations separated | No | Gamepad: one read-only read; TF1: the existing photograph reduced 10 open hypotheses to one byte-level explanation with three candidate mechanisms |
| Owner iterations plausibly avoided | — | Gamepad: one, if wiring holds. TF1: the photograph replaced a diagnostic-only trial; the next package can carry a fix plus pre-registered digests |
| Cost | — | ~500 lines total. Gamepad ~6 s (module from the verified image), TF1 ~5 s. No new dependencies beyond `requirements-dev.txt`. |

Techniques tried and their value here: executing the original driver gave the decisive result. Independent re-implementation, exhaustive enumeration (1,024 states) and mutation testing showed that the model, not just the candidate, was sensitive, and mutation testing found the missing scenario. Byte-transform fault injection plus the driver's own checks served as the TF1 hypothesis generator, and a parameter sweep over the same transforms turned one photographed digest into a byte-exact explanation. SMT, symbolic execution, model checking and Lean were not needed: the decision spaces were small enough to enumerate exactly, and neither failure involved arithmetic invariants. Reach for them when an input space cannot be enumerated (for example DDR timing or DMA descriptor chains).

## Recommendations

**Gamepad.** Implement the Koriki rule (all 22 rows input-only and decide once on Menu/Vol+/Vol−), or a strap-plus-measurement selection. The `selecting_events` model passes every wiring scenario. Before that, prefer the read-only observation in the table above. The bias fault (A pads stuck low everywhere) remains plausible only if the owner's Koriki use does not depend on the five buttons. Ask the owner whether those buttons work in Koriki; this is not a new trial.

**TF1.** Match U-Boot's order between short and block reads: after `ACMD51`, issue the same non-data commands and width change before `CMD17`, or drop `ACMD51` from the read path. Print `STATE` before and after each transfer. Compare the printed digest with the pre-registered values above; a match to the third value would localize the held unit to the controller. A digest alone is enough for these three outcomes. If the result matches none of them, the next diagnostic should emit the 512 returned bytes (QR or hex) and use U-Boot-identical DMA programming: leave `0x28`, `INT_CTL` and strides inherited, or record them before writing. Treat 1-bit versus 4-bit as an explicit variable. Use a self-describing sector, where each word encodes its offset, so shifts, lanes, repeats and truncation are readable directly. Add the reviewed CPU FIFO read of the same LBA as a second transport. Agreement or disagreement between the two transports localizes the fault to the DMA side or the card/controller side.

**Remaining physical uncertainties.** Actual gamepad wiring and idle levels on this unit. The `0x28` and stride inherited values and semantics. Whether 1-bit 512-byte DMA behaves like U-Boot's 4-bit path. The CPU FIFO handshake. Which operation clears the 128-byte unit (draining reads, a non-data command or `SD_EN`), and whether U-Boot's `CMD6` status bytes are themselves stale.

## December 7 L0-BENCH: prospective predictions versus physical results

Recorded from the PR #13 description so that it remains in the repository after merge. Physical record, exact artifact, photographs and host reconciliation: [OBS-012](../../../baremetal/physical/2026-12-07-linux-L0-bench/README.md). The trial used `p3-bench-8e9918a752607` (source `73ce726f3f37ae7d52b36cc834b0bcbcd7d1b5df`), reviewed against research revision `ac13dfafe2018405b3ac3515f432033eeeea917e`. The [pinned offline evidence](https://github.com/CigThePig/ATM7039S/blob/d0acecfee13637c1a3f1b2f9b70aa6fa57628a0a/evidence/linux/part3-bench-review.json) preserves the pre-test expectations; the results below do not revise them.

**Controller: prospective prediction confirmed on the owner unit** (**physical**). The A pads A14/A15/A16/A20/A19 read held at the first sample and registered 0/0. Their C alternatives C21/C20/C7/C8/C9 read released and registered 1/1 for Start, Select, Menu, Vol+ and Vol−. The other twelve controls registered 1/1. Raw diagnostic 17/22, input loss 0. The Koriki rule chose `drop-A`; logical diagnostic 17/17, Held 0, Input loss 0. This validates the alternate responsive-pad prediction and the Koriki selection behaviour on this handheld. It does not establish why the A pads read asserted, the idle levels under stock firmware, or behaviour on other revisions. Carry the rule forward with the original-ARM oracle and negative controls.

**TF1: prospective predictions partially supported; the exact residue model was not reproduced.**

| Variant | Preregistered class / digest prefix | Observed class / digest prefix |
| --- | --- | --- |
| N: CMD17 without SCR | correct / `0b74b609` | correct / `0b74b609` |
| D: SCR then CMD17 | dec6 / `ea1b18b9` | unmatched / `62e39b35` |
| S first CMD17 after SCR | dec6 / `ea1b18b9` | unmatched / `62e39b35` |
| S second CMD17 | held128 / `25f4d70e` | unmatched / `aebe2b77` |

Both SCR reads returned `0285808300000000`. SD_STATE: N CMD17 `00040ca8 → 00040c88`; D/S SCR `00040ca8 → 00041c88`; every post-SCR CMD17 `00041c88 → 00041c88`. Full digests are in OBS-012; they are visual transcriptions, not machine exports. `result=ok` means a completed transfer, not payload integrity.

A correct read without SCR and an identical first post-SCR digest in D and S support a sequence-dependent fault. The `0x1000` difference (MEMRDY in prior register research) appears after SCR and persists at the observed boundaries. This is correlation, not proof of FIFO occupancy, a retained byte count, or causation. The December 6 128-byte model remains a **fitted** exact match to that older digest, not a validated mechanism, and does not fit December 7. No raw returned payload is available.

**Next offline work (proposed, not executed):**

- Re-run the pinned sector/SCR oracle and the parameterized search with both new digests, including prior transfer history (N ran before D and S), byte framing, offsets, stale data and DMA/FIFO state. Keep pre-test predictions apart from any new fitted result.
- Compare the bench register, initialization and reset sequence with the historical TF1 package and the executed original U-Boot: what clears MEMRDY, and the effect of the intervening CMD6/ACMD6/CMD16 and bus-width transitions. Keep the CPU FIFO handshake and DMA register semantics open.
- If the digest search does not discriminate, add bounded raw-payload capture (or an identifiable sector pattern) and state snapshots. The next read-only candidate should read several known LBAs and consecutive full sectors without preceding short transfers, and verify data independently before exposing block storage. Do not enable writes on this evidence.

**Methodology outcome.** One session produced the controller mapping and selection evidence plus three storage variants, with no card rewrite between diagnostics. The original-ARM controller comparison predicted the observed mapping and selection. The SD hypothesis predicted N and the qualitative post-SCR failure but missed the exact D/S digests. Both the success and the miss are recorded; synthetic nominal and held-unit checks were not hardware proof.


## Five-register write replay

A fresh replay of the hash-verified Koriki v1.0 image used the modeled 256 MiB SD2 reference scenario. The
observer captured every Unicorn guest memory-write event from the first original U-Boot instruction until
the verified checkpoint I (`command-loop-entry`, before the command loop executes). It filtered the finished
trace by byte overlap. The trace contains **13,962,660 guest write events**, including **15,271** in the SoC MMIO
aperture. It captured 47 writes to SD_CMD, 50 to SD_CTL, and 48 to DMA0 START.

| Register | Address | Overlapping writes |
| --- | --- | ---: |
| SD_STATE | `0xb0238008` | 0 |
| DMA0 INT_CTL | `0xb0260140` | 0 |
| DMA0 source stride | `0xb026011c` | 0 |
| DMA0 destination stride | `0xb0260120` | 0 |
| DMA0 offset 0x28 | `0xb0260128` | 0 |

The bounded result applies to this model and firmware path. Earlier loader stages, the command loop, other
firmware releases, alternate paths and physical hardware remain outside the capture. Host-side writes, including
modeled DMA commits and device effects, are outside the guest-store trace. Inherited register values and the
hardware meaning of offset `0x28` remain open. [Image and checkpoint identities, trace digest and counts](evidence/tf1-uboot-write-replay.json)

Run from the repository root with the pinned firmware dependencies. Use a new local trace path and keep the raw
trace private because it contains guest RAM write values. The JSON summary is produced only after a verified
checkpoint and a complete trace read.

```sh
umask 077
python tools/acquire_firmware.py koriki-v1.0-release /path/to/firmware --expand
python research/adb/computational/tf1_datapath.py --firmware /path/to/firmware \
  --write-trace /tmp/koriki-uboot-writes.bin --out /tmp/tf1-uboot-replay.json
```
