# OpenOyster controller test

Use the **L0-GAMEPAD** ZIP and matching Windows tools linked from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). This single boot replaces the pending D-pad-only OpenOyster test. The TF1 storage test has its own ZIP.

1. **Prepare the spare.** Restore any previous test and use the same spare Koriki v1.0 card. Cancel Windows format prompts. Leave the new package zipped in Downloads and run this from the matching tools folder in Command Prompt.

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-GAMEPAD --package "%USERPROFILE%\Downloads\ATM7039S-L0-GAMEPAD.zip"
   ```

   Accept the Windows read-only boot check and confirm the displayed spare drive. Wait for verification, then eject.

2. **Boot OpenOyster.** With the handheld off and USB unplugged, put the spare in **TF1**. At the blue L0 recovery screen, check the green kernel CRC. When it says **ARMED**, tap and release POWER. If the CRC fails, let recovery time out.

3. **Try the menu and controller.** Use the D-pad to reach **About this build**, open with **A**, and return with **B**. Open **Controller**. Tap and release each control until the screen says **Tested 17/17 Complete**. A held tile is light green and a tested released tile stays dark green. Try **Up + Right**, **A + L1**, and **B + R2**. Release one first and check that the other stays lit. Tap both ends of the volume rocker and check that the matching labels light.

4. **Check idle and return.** Leave the controller page alone for about a minute, then press a button to check response. Hold **Up + B** together for a second to return Home.

5. **Recover and restore.** Hold **POWER about 10 seconds**. Release immediately at restart, by 15 seconds at the latest. Let blue recovery time out and turn off. Once fully off, run `ATM7039S-BareMetal.cmd restore`. Check that Koriki boots and shuts down normally. If POWER does not restart the handheld, release it and keep the card inserted until power state is certain.

A short result is enough, for example `17/17 | combos and idle OK | recovery and Koriki OK`. If a control stays idle, is already held, or lights the wrong tile, report the control and what lit. A photo of the final screen is optional. Five functions have alternate pins on some boards. This package enables the primary Koriki wiring only. Input counts exclude a release that follows a menu action or lost input.

The candidate only enables the reviewed GPIO inputs. Linux runs from RAM with the established recovery stage. The newly enabled lines can be stuck or unresponsive if the inherited pad state or board layout differs.
