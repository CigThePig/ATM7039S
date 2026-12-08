# OBS-006: RQ2 physical recovery qualification, 2026-12-02

## Scope and provenance

Original ATM7039S Anbernic RG35XX (same owner-operated unit as OBS-003–005; board silkscreen not recorded). Spare Koriki v1.0 card, battery only. No Linux payload. Owner performed the tests and requested incorporation of the results. Source: owner reports, nine supplied photographs/extracted video frames, and six host preparation/restoration logs in the supplied card-data archive. Full videos were not independently reviewed; power-off is operator-observed, not a rail/current measurement. Exact rest durations were instructed but not independently timed. No new authorization follows from this record.

- Tested source: `9677eb57635ddc8472a5ecc0cf02063d9a58bb9e`
- Package `rq-4ec4cb1f55fbc`; stage `r3-96e78a2cbcf8a`; diagnostic format `rcv-diag-2`; profile R.
- uImage: 59,752 bytes; SHA-256 `867f2fcba4961e647690cd8f7e0b634e99b4b09325c4ec7649659d5b8b1df27e`.
- [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/46876667903/artifacts/15600314660); all eight jobs passed for tested revision.
- Owner's local exact-hash approval is recorded in the preparation log. Repository approvals remain empty; no L0/L1/L2 approval.
- Procedure: [RQ2 guide](../../recovery/PHYSICAL-TEST-GUIDE.md), with the documented operator deviations below. Recording at 60 FPS was used; single frames were supplied.

## Clarification of OBS-005 (retrospective owner attestation)

The failed RQ control followed the preceding image's successful 15-second automatic shutdown; the card was restored and the corrective image installed before first power-on. After the red failure screen, the owner held POWER until the device appeared off (approximately 5–6 seconds in usual experience); no automatic restart was observed. The second run was a fresh manual power-on, not an automatic restart. USB was never connected. Exact duration of that earlier hold and PMIC state were not measured. The second run apparently powered off. These statements supersede the earlier unknown starting/recovery conditions in OBS-005; they do not establish that the SD write or shutdown method caused the failure.

## RQ2 test sequence

The owner left the handheld untouched since the last apparent RQ shutdown, restored the spare card on the PC, installed RQ2, and did not boot Koriki between restoration and installation. The preparation log verifies the baseline and image. Three no-input controls were performed, then one confirmation test, long-press recovery from INERT HALT, then a further normal power-on control. All five countdown shutdowns in the initial session were reported successful. Two supplementary tests after Koriki restoration/operation also shut down successfully (see below): seven total with RQ2, no reported red failure screen.

Hex register values below are screen observations, not direct rail measurements. CTL0/1/3 are the displayed one-time startup readings; CTL2 is sampled during countdown.

| Run | Screen at | SYS_CTL0 | SYS_CTL1 | SYS_CTL3 | CTL2 | Ref | Pending | Samples | Read errors / cfg changes / invalid | Outcome |
|---|---:|---|---|---|---|---|---|---:|---|---|
| A1 | 1 s | E0CB | 200F | 4080 | 0680 | 0680 | 0000 | 698 | 0/0/0 | automatic shutdown, owner; magenta default-action banner captured |
| A2 | 11 s | E0CB | 200F | 4080 | 0680 | 0680 | 0000 | 198 | 0/0/0 | automatic shutdown, owner |
| A3 | 7 s | E0CB | 200F | 4080 | 0680 | 0680 | 0000 | 398 | 0/0/0 | automatic shutdown, owner |
| C restart from INERT | 13 s | E0CB | 004F | 4080 | 4680 | 0680 | 4000 | 98 | 0/0/0 | automatic restart, then automatic shutdown, owner |
| C subsequent manual power-on | 12 s | E0CB | 200F | 4080 | 0680 | 0680 | 0000 | 148 | 0/0/0 | normal startup and automatic shutdown, owner |

All five initial-session countdown frames show ARMED, key up, diff 0000, run 0/5, bounces and too-long counts zero. Error counts apply at the captured frames only. The 13-second frame is the restart run, and the 12-second frame the subsequent manual boot; owner explicitly confirmed chronology.

### B: confirmation and physical pending-bit evidence

Orange `PROFILE R: CONFIRMATION ACCEPTED - INERT PAYLOAD (halted)` / `INERT HALT` screen captured. Diagnostic lines:

- press 140 ms / 7 samples; CTL2 at press 8680, release 4684.
- pending at start 0000; rose 4004; read err 0; cfg chg 0; old-mask rejects 7.

Last five rows (hex CTL2/diff/pend; decimal sequence and ms):

| seq | ms | read | CTL2 | diff | pend | key | class |
|---:|---:|---|---|---|---|---|---|
| 287 | 5812 | OK | 8684 | 0000 | 0004 | DOWN | ok |
| 288 | 5832 | OK | 8684 | 0000 | 0004 | DOWN | ok |
| 289 | 5852 | OK | 8684 | 0000 | 0004 | DOWN | ok |
| 290 | 5872 | OK | 8684 | 0000 | 0004 | DOWN | ok |
| 291 | 5892 | OK | 4684 | 0000 | 4004 | UP | ACCEPTED |

Run counter 0 throughout these rows. Physical bit 2 assertion and successful confirmation with the corrected mask are demonstrated. The displayed counter and five consecutive rows support that the previous 0x1fff mask would have rejected this sequence (threshold five); this strongly supports the OBS-004 explanation, not proof of every event in that earlier run. No Linux was started.

### C: hardware recovery

Owner held POWER approximately 10 seconds from INERT HALT until display went black; handheld restarted by itself, recovery appeared, countdown expired and apparent shutdown succeeded. A separate normal power-on also reached recovery and shut down successfully. No extra confirmation was made. Operator was instructed to release when screen went dark or reset became visible, rather than deliberately hold through recovery startup. Therefore the HELD/not-armed state was not explicitly observed on this initial run; no unintended confirmation occurred. The supplementary held-button test below closes this evidence gap. Recovery from a deliberately halted CPU is physically demonstrated; recovery from arbitrary Linux-created hardware states is not.

Observed SYS_CTL1 200F on normal control boots, 004F on automatic reset, 200F on subsequent normal boot; XOR 2040. Consistent with documented wake flags (bit 13 long-press and bit 6 reset), not proof of a general boot-origin classifier. CTL2 4680 after reset differs by short-press pending bit 14 from the ordinary 0680 samples; corrected mask tolerated it. SYS_CTL3 startup 4080 in all five captured countdowns, versus 42A0 immediately before failed write in OBS-005. These are different observation points and do not establish causation.

### D: restore

Initial session's final restore result `restored` at 2026-12-02T12:55:42-05:00. Owner subsequently attested that Koriki boots and shuts down normally. The original boot files and raw boot-region checks passed; no complete filesystem scan or physical rail measurement. This established restoration to the verified baseline at the end of the initial session. RQ2 was subsequently reinstalled for the two supplementary checks; the owner was instructed to leave R installed and the device off after them.

## Host log reconciliation (independently inspected archive)

Archive SHA-256 `6ff2341ba495b0541abd4ab8d02408a9f331baee4fe9323974fac988dededdd8`. Six JSON logs and one original firmware backup. No proprietary firmware, original archive, Windows paths, or photos containing reflections are published; original byte hashes and derived transcriptions are retained here for traceability. Owner retains originals. The backup independently hashes to `1b792401ae06904c85441a07f7e3b7fe32e80aef2a85211ef529fefee461f174` (5,541,472 bytes), matching the original uImage in every log. Logs use local offset -05:00.

| Log | Time | Result | Original log SHA-256 |
|---|---|---|---|
| prepare-20261202-023850.json | 02:38:50 | R prepared, 2d211b0a… | e556232a787baa45327c33983ac605e5e083c2e3e4a44a05a23721ddcd85cb84 |
| restore-20261202-053118.json | 05:31:11 | restored | 2f349f4e7f2fff6f83a72eedbd0e9f0dbcd271c8073b5e943a0b30a7d1a6b8f2 |
| prepare-20261202-053429.json | 05:34:29 | RQ prepared, 49f113eb… | 59a90e2a5dc3f7f2b2dc26b33f76db24cb86a446530bce51b3087e1699c3712b |
| restore-20261202-121639.json | 12:16:28 | restored | 0842d9fb9b217bc7034495ad8a063aea4d407b1d54d6ff4532409da69430629b |
| prepare-20261202-121957.json | 12:19:57 | RQ2 prepared, 867f2fcb… | a53e6b26d27e42a60c033638e7643d99bdc5075d4b643d0ded66539a1bcb962a |
| restore-20261202-125548.json | 12:55:42 | restored | aa2edd1d84b31e1b122cf22b79cf02ef6645d150bd872dd02ec29bcfc9c3d6ab |

Every prepare baseline and raw check passed; written uImage equals approved hash. Every restore after-check and raw check passed. Restore 1 and 2 classified the outgoing R uImage as unknown/FAIL before restore (its exact hash nevertheless matches the preceding preparation); this is not a post-restore failure. Initial session's final restore recognizes part3-R and verifies its hash. All three restore logs have empty restored_other_files. Raw checks: early-region.bin and u-boot.uimage equal catalogue; SFVD present. Baseline release image SHA-256 `d5bd300740884d80faee2fd3ae70d91f86e6a316610c56efc0e1f7545539d6ae`. Boot file hashes across checks:

| File | SHA-256 |
|---|---|
| original uImage | 1b792401ae06904c85441a07f7e3b7fe32e80aef2a85211ef529fefee461f174 |
| ramdisk.img | a64bfd03833d7b748dc4ef8121c3c8245c244993c3fccb97880cfa889ff788a9 |
| kernel.dtb | ad4b8b4dd98fbb95bde8854ff0bd9c2e870c3c0c21f27be0122c741f36686f0f |
| uEnv.txt | 1dd2ae2422c8d611a5e3fe3960fc5a37f050152f49bf5ec5160dc989a1297d4a |
| boot.scr | absent, PASS |

## Supplied screen evidence fingerprints (original JPEG bytes, not published)

| Source | Observation | SHA-256 |
|---|---|---|
| 21044.jpg | A1 countdown | e7c2aa258d77c914de1af13b04594d2bac5ee0578ee31cb0d9a1ccbc2821920d |
| 21048.jpg | A1 POWERING OFF banner | 10c1e6ae6de32b877d19ed11b794164407335e53e8a34b3ba6b29ea79bd0a611 |
| 21054.jpg | A2 countdown | 30f5749ab438b0cffcabd083680ce5b522dab79c5adc099843138e8af7c3bf72 |
| 21058.jpg | A3 countdown | 3d49a29695dc939e7a0785b3e2c49c4486a6e4f59b8474fcc18e45abe72a3e43 |
| 21062.jpg | B accepted / INERT HALT | 4a741d5652312474798c19b8b3508615775aae5803693c563b5cd4d68e4e289c |
| 21066.jpg | C automatic restart | 32e05fc4c2a7ea182a2f14c431fced371edaf67c39895b7643990676b67c4a4a |
| 21065.jpg | C subsequent manual startup | 0e0da3ef6cc466d59a60bf66286bb62bd2753e20916c703b5d861aefd9aef146 |

## Supplementary RQ2 physical qualification: post-Koriki state and held-button rejection

After the verified restore and normal Koriki boot/shutdown, the owner reinstalled the same RQ2 recovery-only build (display confirms r3-96e78a2cbcf8a / rcv-diag-2 / profile R). The procedure was battery-only, same spare card, no new Linux approval. The owner supplied two additional screen frames and confirmed both countdown shutdowns. The subsequent PC installation log has not been supplied; the earlier archive pertains to the initial session only.

| Run | Screen at | SYS_CTL0 | SYS_CTL1 | SYS_CTL3 | CTL2 | Ref | Pending | Samples | Read errors / cfg changes / invalid | Outcome |
|---|---:|---|---|---|---|---|---|---:|---|---|
| Supplemental 1: first boot after Koriki operation/reinstallation | 12 s | E0CB | 2017 | 4280 | 0A80 | 0A80 | 0000 | 148 | 0/0/0 | ARMED, key up; automatic shutdown confirmed |
| Supplemental 2: reset from INERT while holding POWER | 14 s | E0CB | 004F | 4080 | A680 | 0680 | 2000 | 48 | 0/0/0 | HELD/not armed, key DOWN; automatic shutdown confirmed after release |

Both frames show read OK, diff 0000, run 0/5, bounces 0, too long 0. The owner explicitly reported continuing to hold POWER after restart from INERT HALT; the screenshot shows the yellow `POWER key HELD - release it first (not armed)` indicator. The corrected recovery stage recognized the inherited held key and did not accept it as fresh confirmation. The owner confirmed the subsequent automatic shutdown. The intermediate arming transition was not separately photographed, and the duration of this second reset hold was not independently measured. No new confirmation was reported after the reset. Linux was not started.

**Interpretation:** the post-Koriki control supplies a successful shutdown with different starting PMIC state (CTL1 2017, CTL3 4280, CTL2 0A80). CTL2 matches the sampled value in the earlier failed OBS-005 control; CTL3 differs from the earlier 42A0 observed at the failing write, so neither the exact original starting state nor the fault was reproduced. The held-key reset repeats CTL1 004F and demonstrates CTL2 key-down bit 15 plus pending bit 13 while the corrected configuration comparison remains unchanged. This completes the outstanding physical held-button rejection criterion for the RQ2 recovery route. Seven owner-observed countdown shutdowns across both sessions are not a statistical reliability guarantee or proof of a transport correction.

Additional original JPEG fingerprints (bytes independently hashed; photographs not published):

| Source | Observation | SHA-256 |
|---|---|---|
| 21069.jpg | Post-Koriki control | 13e8f1e501111c1d2bfc634fde98c12d2e065c6d024180e42f102b5cec6f09cd |
| 21072.jpg | Held POWER across INERT reset | 235651eaf44ae332742c08a6bc59ed3f3c2e3bf4814d2bedf71f321be1a1fb21 |

## Qualification and next gate

- A: three no-input controls passed (operator-observed).
- B: passed; physical bit-2 pending behaviour validated.
- C: reset from INERT, default shutdown, subsequent normal startup and shutdown passed; the supplementary test physically demonstrated held-button rejection during restart and shutdown after release.
- D: verified host restore and owner-confirmed normal Koriki boot/shutdown passed.
- PB-1: defined RQ2 physical recovery qualification satisfied for the deliberate INERT HALT path, including the previously missing held-button criterion. This does not guarantee recovery from arbitrary Linux-created hardware states; residual shutdown risk remains part of L0 review.
- OBS-005 shutdown failure cause remains unresolved; no diagnostic failure window was captured in RQ2. Seven clean shutdowns in this build across the observed starting states are encouraging, not a fix or reliability guarantee. Instrumentation could change timing. No rail measurement.
- Modern Linux remains physically untested. Review the exact L0 artifact, all four file hashes, current recovery qualification and remaining limitations before any separate owner approval. No automatic promotion or merge. No code or build input changes in this evidence update.
