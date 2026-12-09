# OpenOyster test bench (L0-BENCH)

Use the Windows tools from [the matching checkout](https://github.com/CigThePig/ATM7039S/archive/d0acecfee13637c1a3f1b2f9b70aa6fa57628a0a.zip). Extract the GitHub artifact, then keep the inner **ATM7039S-L0-BENCH.zip** intact. One boot records which pads respond to the five shared controls, how many controls work with the Koriki rule and which SD read digests match the predictions. The controller pages remain available after an SD failure. [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/47898237255/artifacts/16096545425) · [Handheld trial PR](https://github.com/CigThePig/ATM7039S/pull/12) · [Research PR](https://github.com/CigThePig/ATM7039S/pull/13)

1. **Prepare the spare.** Restore any previous test first. Use the verified spare Koriki v1.0 card and cancel any Windows format prompts. Leave the package zipped in Downloads. From the matching tools folder in Command Prompt, run:

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-BENCH --package "%USERPROFILE%\Downloads\ATM7039S-L0-BENCH.zip"
   ```

   Accept the Windows read-only check and look for `PASS: TF1 LBA 4097`. Confirm the displayed spare drive. Wait for all four boot files to verify, then eject.

2. **Boot.** With the handheld off and USB unplugged, leave TF2 empty and put the spare in **TF1**. At the blue **L0** screen, check the green kernel CRC. At **ARMED**, tap and release POWER. If the CRC fails, let recovery time out.

3. **Controller wiring.** Leave the controls released as Linux starts so the first sample measures idle levels. Choose **Tests**, then **Controller wiring (22 pads)**. Tap and release every control once. Start, Select, Menu, Vol+ and Vol- each have two rows: their usual pad (A14, A15, A16, A20, A19) and their alternate pad (C21, C20, C7, C8, C9). Note which row lights for each one. A row that is lit before you press anything means that pad reads as held. Hold **Up + B** for a second to return.

4. **Controller with the Koriki rule.** Choose **Controller (Koriki rule)**. The top right shows the rule's choice: `drop-A`, `drop-C`, `undecided` or `unknown` after input loss. Tap and release each control and record the tested count. Hold **Up + B** to return.

5. **SD reads.** Choose **Run SD reads N, D, then S** and leave the controls alone. The bench runs the variants once, in that order. The **Results** screen opens when they finish.

6. **Photograph the Results screen.** It shows the Koriki choice and count, the shared-pad rows, and the SD verdicts with digest prefixes. For the full digests and SD_STATE values, open **SD result N**, **SD result D** or **SD result S** from the Tests menu. These pages show the saved result. **B** returns.

7. **Recover and restore.** Hold **POWER about 10 seconds**. Release immediately at restart, by 15 seconds at the latest. Let blue recovery time out and turn off. If POWER does not restart the handheld, release it and keep the card inserted until the power state is certain. Once fully off, run `ATM7039S-BareMetal.cmd restore`. Check that Koriki boots and shuts down normally.

The Results photo and one line are enough. For example: `photo | recovery and Koriki OK`. Otherwise give the Koriki choice and count, which pads lit, and the SD verdicts.

## Reading the SD verdicts

Each read is a SHA-256 of the fixed sector LBA 4097, matched against digests fixed before this test:

| Verdict | Meaning |
|---|---|
| `correct` | The exact sector, as Koriki stores it |
| `dec6` | The December 6 result again: SCR bytes, zeros, then the first 384 sector bytes |
| `held128` | The last 128 bytes of the sector first, then the first 384 |
| `lba-1`, `lba+1`, `word-swap` | Matches a neighbouring sector from the pinned Koriki image, or the expected sector with byte order reversed in each 32-bit word |
| `unmatched` | Photograph the full digest from the corresponding **SD result** screen |
| `evidence lost` | The request completed and the bench could not recover its complete result |
| `fail` | The read stopped; the stage and error are shown, and SD reads stay off until restart |
| `skipped` | Not run, because an earlier SD read failed in this boot |

PR #13's reading of December 6 predicts `correct` for N, `dec6` for D and `dec6, held128` for S. The detail line `result=ok` records a completed transfer. The digest class records whether its data matched.

## What could go wrong

- **Five more input pads.** C7, C8, C9, C20 and C21 are switched to inputs, as Koriki does at every boot. The bench never drives any pad as an output. If a pad is wired differently on this board, its row may look stuck or dead. That is a finding, not a fault.
- **SD reads only.** The bench sends at most four CMD17 sector reads and two ACMD51 SCR reads in the boot. Before each variant it resets only the SD2 controller. The driver has no write, erase or format commands. After any failed or timed-out read, it refuses further SD access until restart.
- **A stalled screen.** As with L0-TF1, a controller or DMA fault can freeze this boot. The POWER recovery above is the way out. It worked in the earlier L0 trials.
- **Nothing here has run on the handheld yet.** All checks so far ran in emulation.
