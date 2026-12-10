# OpenOyster suite on the original RG35XX

Use the exact OpenOyster download linked from [PR #15](https://github.com/CigThePig/ATM7039S/pull/15). Extract the outer Actions archive, then extract **ATM7039S-OPENOYSTER-WINDOWS.zip** into a new folder. Keep **ATM7039S-OPENOYSTER-SUITE.zip** intact. The Windows folder includes the three requests for that exact ZIP. Use the matching folder and the verified spare Koriki v1.0 card.

| Session | Checks |
| --- | --- |
| **L0-NATIVE** | CPU0, DMA memcpy, read-only TF1 initialization and data after SCR, clocks and a PMIC revision read |
| **L0-PERIPH** | CPU0, backlight, temperature, soft watchdog, read-only RTC and ADC, display; Linux has no SD-card stack. Audio, USB and PMIC interrupts are disabled. |
| **L0-SMP** | Four-core bring-up, coherency, local timers and IPIs. It runs in a separate boot without the native peripheral or DMA drivers. |

1. From Command Prompt in the extracted tools folder, prepare the spare. Replace the path with the actual location of the intact inner ZIP. Follow the spare-card confirmation.

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-NATIVE --package "C:\path\ATM7039S-OPENOYSTER-SUITE.zip"
   ```

2. With the handheld off and USB unplugged, put the spare in TF1 and leave TF2 empty. At blue recovery, check the green kernel CRC. At **ARMED**, tap and release POWER.
3. Choose **Run all compatible tests**. Photograph **Results** and use **X** in the test list to open details for failures, partial or inconclusive results. In **L0-PERIPH**, watch for the screen to dim and brighten. If the display mode check passes, select **Screen check**, press **A**, and report the bars after the menu returns. If the screen stays on the bars or the suite reports uncertain DMA state, recover. Skip the controller retest unless the controls behave unexpectedly.
4. Hold POWER for about 10 seconds and release as soon as it restarts, by 15 seconds at the latest. Let blue recovery shut down. If it cannot restart, release POWER and leave the spare installed until the power state is clear. Once off, run `ATM7039S-BareMetal.cmd restore`. Verify the spare boots Koriki and shuts down normally.
5. Repeat with **L0-PERIPH**, then **L0-SMP**, restoring after each run. In L0-SMP, capture the coherency and local timer/IPI details. If a session never reaches the menu, photograph the screen after one minute and follow the recovery step.

The display can remain on the bars if restoration cannot be confirmed. A stalled native storage operation can leave a kernel request active after the menu timeout, so the suite then suppresses dependent tests until recovery. An armed secondary core that misses its acknowledgement halts the SMP boot to keep its startup data available. Hardware results and recovery outcomes should be recorded independently.
