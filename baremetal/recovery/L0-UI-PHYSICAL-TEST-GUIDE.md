# L0-UI: first interactive OpenOyster screen

**Question:** Does the first real menu stay responsive and navigate correctly on the handheld? This is one boot, not another D-pad mapping test.

- Use only the same known spare Koriki v1.0 card. Restore a previous trial first. Cancel Windows format prompts.
- From the matching tools folder in Command Prompt, with the package left zipped in Downloads:
  ```cmd
  ATM7039S-BareMetal.cmd prepare-part3 --profile L0-UI --package "%USERPROFILE%\Downloads\ATM7039S-L0-UI.zip"
  ```
- Approve the Windows read-only check. Confirm the displayed spare drive. Eject after all four files verify. Insert into **TF1** with the handheld off and USB unplugged.
- Boot. Check the blue **L0** recovery screen and green kernel CRC. At **ARMED**, tap and release POWER.
- In *OpenOyster prototype*, press **Down → Right → Left → Up → Right**. Expect **About this build**, then **Home**, then **Input status**. On Input status, hold and release Down; it should show **HELD** then **RELEASED**. Leave it for a minute, then press **Left**; it should still go back Home. No timer ends the UI.
- Hold **POWER ~10 seconds**. Release immediately at restart, by 15 seconds. Let blue recovery time out and turn off. Once fully off, restore with `ATM7039S-BareMetal.cmd restore` and check normal Koriki boot and shutdown.

If the CRC is wrong, don't confirm handoff. If the UI is blank or hangs, capture the last screen and try the normal POWER recovery once. If no restart occurs within 15 seconds, release POWER, stop, and keep the card inserted until power state is certain. Do not improvise a reset or remove a live card.

Only `ramdisk.img` differs from the tested graphical D-pad boot files. No new device driver, storage access or Linux PMIC shutdown is enabled. Loss of the UI or failure to boot are possible; the previous POWER-to-recovery route is unchanged, not guaranteed for arbitrary hangs.

One short note on whether navigation worked after the idle period, POWER returned to recovery, and Koriki restored normally is enough. A photo of any unexpected screen is useful.
