# L0-INPUT-GFX · Graphical D-pad trial

Use the [original L0-INPUT trial](L0-INPUT-PHYSICAL-TEST-GUIDE.md) first. It gives you a control for the same buttons and POWER exit. Restore the spare card before installing the graphical build.

[Exact graphical download](https://github.com/CigThePig/ATM7039S/actions/runs/47573738045/artifacts/15955556869) · [Windows checkout](https://github.com/CigThePig/ATM7039S/archive/e76f40d6c9b497c99ce52dac1730b7ef5b677c91.zip) · [Archive and boot-file hashes](approval-request-l0-input-gfx.json) · [Offline evidence](../../linux/part3/input/graphical-verification.md)

| Identity | Expected |
| --- | --- |
| Package | `p3-input-gfx-3205875a908bb` |
| On-screen init | `ig-a72eca22eacd6` |
| Recovery | Blue **L0** screen with a green kernel CRC |

1. With the RG35XX off, put the restored spare Koriki v1.0 card in Windows. Cancel format prompts. Save the original download as `ATM7039S-L0-INPUT-GFX.zip` in Downloads. At the repository in Command Prompt, run the command below, allow the Windows prompt for the read-only boot-region check, confirm the spare drive once, then check the four install results and eject. Keep your existing `baremetal\card-data` folder.

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-INPUT-GFX --package "%USERPROFILE%\Downloads\ATM7039S-L0-INPUT-GFX.zip"
   ```

2. Keep USB disconnected. Start filming the display and power indicator before turning on. At the blue **L0** screen, check the green kernel CRC. At **ARMED**, tap and release POWER to start Linux. Film the init ID and the screen with your hands off first.
3. During the 60-second window, tap **Up, Down, Left, Right** once each. Hold **Up** for two seconds. While still holding it, try adding **Right**. Lift Up first, pause with Right held, then release Right. Film what the pad and tiles actually do. If your thumb cannot isolate that release, record how it behaved and continue.
4. Film **Window complete**, all four tiles, their press/release counts and **Loss**. If the sequence registered exactly, Up and Right each show **2 / 2**, Down and Left **1 / 1**, all **RELEASED**, and **Loss 0**. Lower or different counts are useful evidence. A lit tile should say **HELD**.
5. While filming, hold POWER about 10 seconds, then release at restart by 15 seconds. Let blue recovery time out and shut down on its own. Keep the card inserted while powered or uncertain. If the CRC or identity is wrong, recovery fails, or you see an electrical abnormality, stop and record the last visible state.
6. Once off, put the spare back in Windows and run `ATM7039S-BareMetal.cmd restore`. Check the four restored files and raw-region PASS rows. Eject and confirm normal Koriki boot and shutdown. Keep the video separately. To package the logs with an optional `observation.txt`, use `ATM7039S-BareMetal.cmd collect --profile L0-INPUT-GFX --media "PATH-TO-MEDIA"`.

The handheld trial establishes which physical buttons register, whether the pad can make and break the diagonal as expected, what the panel displays, and whether this screen exits through recovery and the spare restores normally. Linux leaves PMIC shutdown disabled.
