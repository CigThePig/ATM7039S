# OpenOyster test bench (L0-BENCH)

Use the **L0-BENCH** ZIP and matching Windows tools linked from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). One boot answers the open handheld questions from [PR #13](https://github.com/CigThePig/ATM7039S/pull/13). It shows which pads the five shared controls use and whether the Koriki selection rule gives all 17 controls. It also shows which of the pre-registered SD read predictions holds. You pick each test from a menu. A failed test does not end the session, so the other tests still run.

1. **Prepare the spare.** Restore any previous test first. Use the verified spare Koriki v1.0 card and cancel any Windows format prompts. Leave the package zipped in Downloads. From the matching tools folder in Command Prompt, run:

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-BENCH --package "%USERPROFILE%\Downloads\ATM7039S-L0-BENCH.zip"
   ```

   Accept the Windows read-only check and look for `PASS: TF1 LBA 4097`. Confirm the displayed spare drive. Wait for all four boot files to verify, then eject.

2. **Boot.** With the handheld off and USB unplugged, leave TF2 empty and put the spare in **TF1**. At the blue **L0** screen, check the green kernel CRC. At **ARMED**, tap and release POWER. If the CRC fails, let recovery time out.

3. **Controller wiring.** Choose **Tests**, then **Controller wiring (22 pads)**. Tap and release every control once. Start, Select, Menu, Vol+ and Vol- each have two rows: their usual pad (A14, A15, A16, A20, A19) and their alternate pad (C21, C20, C7, C8, C9). Note which row lights for each one. A row that is lit before you press anything means that pad reads as held. Hold **Up + B** for a second to return.

4. **Controller with the Koriki rule.** Choose **Controller (Koriki rule)**. The top right shows the rule's choice: `drop-A`, `drop-C` or `undecided`. Tap and release each control until the screen says **Tested 17/17 Complete**. Hold **Up + B** to return.

5. **SD reads.** Choose **SD reads N, D, then S** and do not press anything. The three reads take a few seconds each. The **Results** screen opens when they finish.

6. **Photograph the Results screen.** It holds every answer: the Koriki choice and count, the shared-pad rows, and the SD verdicts with digest prefixes. Each **SD read** test on the Tests menu also has its own detail screen if you want extra photos. **B** returns.

7. **Recover and restore.** Hold **POWER about 10 seconds**. Release immediately at restart, by 15 seconds at the latest. Let blue recovery time out and turn off. If POWER does not restart the handheld, release it and keep the card inserted until the power state is certain. Once fully off, run `ATM7039S-BareMetal.cmd restore`. Check that Koriki boots and shuts down normally.

The Results photo and one line are enough. For example: `photo | recovery and Koriki OK`. Otherwise give the Koriki choice and count, which pads lit, and the SD verdicts.

## Reading the SD verdicts

Each read is a SHA-256 of the fixed sector LBA 4097, matched against digests fixed before this test:

| Verdict | Meaning |
|---|---|
| `correct` | The exact sector, as Koriki stores it |
| `dec6` | The December 6 result again: SCR bytes, zeros, then the first 384 sector bytes |
| `held128` | The last 128 bytes of the sector first, then the first 384 |
| `lba-1`, `lba+1`, `word-swap` | A neighbouring sector, or byte order reversed in each 32-bit word |
| `unmatched` | None of the above. That test's **SD read** screen shows the full digest; photograph it |
| `fail` | The read stopped; the stage and error are shown, and SD reads stay off until restart |
| `skipped` | Not run, because an earlier SD read failed in this boot |

PR #13's reading of December 6 predicts `correct` for N, `dec6` for D and `dec6, held128` for S. Any other combination is still a useful result.

## What could go wrong

- **Five more input pads.** C7, C8, C9, C20 and C21 are switched to inputs, as Koriki does at every boot. The bench never drives any pad as an output. If a pad is wired differently on this board, its row may look stuck or dead. That is a finding, not a fault.
- **SD reads only.** The bench sends the same read-only commands as L0-TF1, up to four times in this boot. Before each run it resets only the SD2 controller. The driver has no write, erase or format commands. After any failed or timed-out read, it refuses further SD access until restart.
- **A stalled screen.** As with L0-TF1, a controller or DMA fault can freeze this boot. The POWER recovery above is the way out. It worked in the earlier L0 trials.
- **Nothing here has run on the handheld yet.** All checks so far ran in emulation.
