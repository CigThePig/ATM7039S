# L0-TF1 read-only test

Use the exact L0-TF1 ZIP and matching Windows tools linked from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). The one handheld boot checks SD discovery, the 8-byte SCR, SD2 IRQ delivery, channel 0 DMA completion and the SHA-256 of LBA 4097.

1. Use only the verified spare Koriki v1.0 card. Restore any previous trial first. Cancel Windows format prompts. From the matching tools folder in Command Prompt, run:

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-TF1 --package "%USERPROFILE%\Downloads\ATM7039S-L0-TF1.zip"
   ```

   Accept the Windows read-only check. Look for `PASS: TF1 LBA 4097`. Confirm the displayed spare drive. Wait for all four boot files to verify, then eject the card.

2. With the handheld off and USB unplugged, leave TF2 empty and put the spare in **TF1**. Boot to the blue **L0** screen. Check the green kernel CRC. At **ARMED**, tap and release POWER once. If the CRC fails, leave the handoff unconfirmed and let recovery shut down.

3. The Linux screen should show the SDHC/SDXC discovery, CMD51 IRQ/DMA and SCR bytes, CMD17 IRQ/DMA, then `TF1 RESULT PASS SDHC SCR IRQ DMA LBA 4097 SHA256`. On `TF1 RESULT FAIL` or if it stops advancing, photograph the last screen including its stage, command and error. Allow up to 15 seconds for a result after Linux starts.

4. Hold **POWER about 10 seconds**. Release immediately at restart, by 15 seconds at the latest. Let blue recovery time out and turn off. If there is no restart, release POWER, stop, and leave the card inserted until the power state is certain. Once fully off, use `ATM7039S-BareMetal.cmd restore`, verify the four files and raw boot region, and check normal Koriki boot and shutdown.

The handheld uses the inherited card rail and a stock identification divider for SD2. The test issues discovery and metadata commands before the fixed-sector read. The test has no card-write command, block-device registration, mounts or internal-storage access. A controller or DMA failure can stall this boot. POWER recovery was demonstrated with L0 and remains the route to try once.

Use one line to report back. `TF1 PASS or last stage/CMD/error | POWER recovery yes/no | restore and normal Koriki boot/shutdown yes/no`.
