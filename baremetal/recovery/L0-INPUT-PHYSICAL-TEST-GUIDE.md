# L0-INPUT · One D-pad and recovery trial

## Artifact status

**Ready for one owner-confirmed D-pad and recovery trial.** [Exact CI download](https://github.com/CigThePig/ATM7039S/actions/runs/47559437962/artifacts/15949437408) · [Matching Windows checkout](https://github.com/CigThePig/ATM7039S/archive/1b0f8fa0b2d2dfa4056a076a2083a1d8764cd474.zip) · [Verified request and four SHA-256 hashes](approval-request-l0-input.json)

| Item | Reviewed value |
| --- | --- |
| Artifact source | [`73d354748caf41059edb1d2ffd319d8386c65227`](https://github.com/CigThePig/ATM7039S/commit/73d354748caf41059edb1d2ffd319d8386c65227) |
| Package | `p3-input-4f79bcfe75763` |
| Init ID on the input screen | `ii-8e9a39ea1ef56` |
| Kernel / recovery | `li-ecf3b20565447` / `r3-96e78a2cbcf8a`. The blue stage still identifies itself as `L0`. |

The installer checks the original ZIP and the four boot files. One spare-drive confirmation covers this session. [Offline results](../../linux/part3/input/verification.md#published-artifact)

## One session on the spare Koriki card

1. With the original RG35XX off, put the spare Koriki v1.0 card in Windows. Use the checkout linked by the artifact status and keep your existing `baremetal\card-data` folder. If another profile is installed, restore the card first. Cancel any Windows format prompt.
2. Save the reviewed ZIP as `ATM7039S-L0-INPUT.zip` in Downloads. In Command Prompt at the repository, run the command below. Confirm the displayed spare drive letter once after the exact archive and backups verify. Check the four install results, then eject the card.

   ```cmd
   ATM7039S-BareMetal.cmd prepare-part3 --profile L0-INPUT --package "%USERPROFILE%\Downloads\ATM7039S-L0-INPUT.zip"
   ```

3. Start recording the screen and power indicator. Leave USB disconnected, insert the card while off, and turn on. At the blue recovery screen, check **L0** and the green kernel CRC. At **ARMED**, briefly press and release POWER to start Linux.
4. Start with your hands off. Once the D-pad prompt appears, tap and release **Up, Down, Left and Right** in order. Hold **Up** for a couple of seconds and release. Try one natural diagonal and release. Look for the matching state as you press, and for each direction to return to **up**. The hold should add a press and release without repeats. Record what the diagonal actually produces.
5. Film the final screen after the 60-second window. Get the init ID, counts for each direction, final released state and queue loss. Look for all four directions observed, zero repeats and loss, and **Linux PMIC shutdown disabled**. A completed window can still report missing directions.
6. While filming, hold POWER about 10 seconds and release when restart is apparent, by 15 seconds. Let the blue recovery screen time out and shut down with no input. Keep the card inserted while powered or uncertain. If a wrong identity, bad CRC, unexplained reset, electrical abnormality or failed recovery occurs, stop and record the last visible state.
7. Once off, run `ATM7039S-BareMetal.cmd restore`. Check all four restored files and the raw-region PASS rows. Eject the card and verify normal Koriki boot and shutdown. Keep the video and logs. You can package the logs and a short `observation.txt` with `ATM7039S-BareMetal.cmd collect --profile L0-INPUT --media "PATH-TO-MEDIA"`.

A working trace supports continuing into an interactive input UI on this unit. A missing device points to bind or resource review. A registered device with stuck levels calls for reviewing the inherited mux, bias and sampling evidence before adding any operation. A wrong direction calls for checking the exact build against the release map and physical label. Queue loss leaves edge counts incomplete. A failed exit or restore is a separate outcome from input. [Access review](../../linux/part3/input/verification.md) · [Prior L0-DEV observation](../physical/2026-12-05-linux-L0-part7-and-dev/README.md)
