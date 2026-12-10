# OpenOyster storage test on the original RG35XX

Download the [CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/48267955643/artifacts/16265329704), extract the outer archive and keep the inner **ATM7039S-L0-BENCH.zip** intact. Use the [Windows tools from the draft branch](https://github.com/CigThePig/ATM7039S/archive/refs/heads/related-owl-linux.zip). The [current request](approval-request-l0-bench.json) identifies package `p3-bench-082c5828237d8`. The older OBS-012 package and instructions are [preserved at the tested revision](https://github.com/CigThePig/ATM7039S/blob/d0acecfee13637c1a3f1b2f9b70aa6fa57628a0a/baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md).

1. **Prepare the verified spare Koriki card.** Restore an earlier experiment if needed. Cancel any Windows format prompt. Put the inner ZIP in Downloads and run this from the matching tools folder in Command Prompt.

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-BENCH --package "%USERPROFILE%\Downloads\ATM7039S-L0-BENCH.zip"
   ```

   Accept the read-only check, confirm the displayed spare, wait for the four boot files to verify and eject.

2. **Boot once.** With the handheld off and USB unplugged, insert the spare in TF1 and leave TF2 empty. At the blue L0 screen, verify the green kernel CRC. At **ARMED**, tap and release POWER. A failed CRC means let recovery time out.

3. **Run the SD reads.** From **Tests**, select **Run SD reads N, D, then M**. The **Results** screen opens at completion. Take a photo. If D is unmatched or M fails, also photograph that **SD result** page for the full digest or error. The controller page is available for a quick input smoke test in the same boot. A new 22-pad survey is unnecessary.

4. **Recover and restore.** Hold POWER for about 10 seconds. Release immediately on restart, by 15 seconds at the latest. Let blue recovery time out and shut down. If POWER does not restart the handheld, release it and leave the spare inserted until the power state is certain. Once off, run `ATM7039S-BareMetal.cmd restore`. Check that Koriki boots and shuts down normally.

| Result | Meaning |
| --- | --- |
| N `correct,correct` | Two consecutive single-sector reads passed, with no SCR. |
| D | The single post-SCR read repeats the OBS-012 comparison. Any mismatch is useful evidence. |
| M `correct,correct` | One two-sector read returned both expected sectors. The detail page also shows the CMD12/CMD13 stop status. |
| `fail` or `skipped` | An earlier transport error stopped storage testing for this boot. Photograph the failed page. |

The bench reads only the two fixed sectors and the card’s SCR. It uses the same CPU0 configuration and recovery stage as the earlier bench, with no card data writes. A stalled SD2 command or DMA transfer can freeze the boot. The established POWER reset recovered earlier L0 experiments. A photo and a line such as “recovery and Koriki OK” are enough.
