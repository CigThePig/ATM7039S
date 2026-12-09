# OpenOyster suite on the original RG35XX: native drivers, then four cores

Download the [CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/48309740063/artifacts/16288732076), extract the outer archive and keep the inner **ATM7039S-OPENOYSTER-SUITE.zip** intact. Use the [Windows tools from the draft branch](https://github.com/CigThePig/ATM7039S/archive/refs/heads/related-owl-linux.zip). One ZIP holds two profiles. Each has its own request: [L0-NATIVE](approval-request-l0-native.json) and [L0-SMP](approval-request-l0-smp.json), both naming package `p3-suite-364251d70743d` (ZIP SHA-256 `26f490b5ab5080b5ae1675def5faf08b37a995650e43626b1fe9907b63e83bf1`). Run the two sessions in this order, with a restore between them. L0-SMP has no DMA or storage driver, so a first-time coherency problem cannot be confused with a new DMA path.

## Session 1: L0-NATIVE

1. **Prepare the verified spare Koriki card.** Restore an earlier experiment if needed. Cancel any Windows format prompt. Put the inner ZIP in Downloads and run this from the matching tools folder in Command Prompt.

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-NATIVE --package "%USERPROFILE%\Downloads\ATM7039S-OPENOYSTER-SUITE.zip"
   ```

   Accept the read-only check, confirm the displayed spare, wait for the four boot files to verify and eject.

2. **Boot once.** With the handheld off and USB unplugged, insert the spare in TF1 and leave TF2 empty. At the blue L0 screen, verify the green kernel CRC. At **ARMED**, tap and release POWER. A failed CRC means let recovery time out.

3. **Run the tests.** On the home screen choose **Run all compatible tests**. Tests take up to a few minutes. The **Results** screen opens at completion. Take a photo. Then use **Tests**, highlight any test that is not PASS or N/A and press **X**. Photograph its details. **Repeat failed tests** is optional. A quick controller check is available under Tests; a new 22-pad survey is unnecessary.

4. **Recover and restore.** Hold POWER for about 10 seconds. Release immediately on restart, by 15 seconds at the latest. Let blue recovery time out and shut down. If POWER does not restart the handheld, release it and leave the spare inserted until the power state is certain. Once off, run `ATM7039S-BareMetal.cmd restore`. Check that Koriki boots and shuts down normally.

## Session 2: L0-SMP

Repeat steps 1–4 with `--profile L0-SMP` and the same ZIP. In step 3, run all tests and photograph **Results**, plus the details of **Cross-CPU coherency** and **Local timers and IPIs**. If the screen never reaches the home menu, wait one minute, photograph the screen and recover as in step 4.

## Reading the results

| Result | Meaning |
| --- | --- |
| PASS | The check met its stated condition. |
| FAIL | The driver or device answered, and the answer was wrong. The details show what differed. |
| PARTIAL | Some parts passed. For storage this usually names the sectors or regions that differed. |
| INCONCLUSIVE | No usable answer, for example a deadline expired. The rest of that group is skipped for this boot. |
| N/A | This profile does not include the device. |
| NOT TESTED | The test was not run in this boot. |

TF1 is read-only in both kernels: the native SD2 driver refuses every write, erase and protect command, and no filesystem is built in. The PMIC test sends one register read to address 0x65 and changes no setting. A stalled SD2, DMA or I2C request can freeze the boot. The established POWER reset recovered earlier L0 experiments. A photo of each Results screen and a line such as "recovery and Koriki OK" are enough.
