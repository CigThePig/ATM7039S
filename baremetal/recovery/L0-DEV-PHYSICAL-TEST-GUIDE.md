# L0-DEV · One completion and recovery trial

Can the original RG35XX boot this development profile and reach a known powered-off state by resetting from its normal completion screen? A successful run establishes the exit route for this exact completion state. OBS-006 covered INERT HALT, and OBS-007 covered a specific Linux shutdown failure. The intermittent recovery shutdown observed in OBS-005 remains open.

**Ready for one owner-confirmed completion and exit trial.** [Exact L0-DEV download](https://github.com/CigThePig/ATM7039S/actions/runs/47464073501/artifacts/15910114065) · [Trusted request](approval-request-l0-dev.json) · [Offline verification](../../linux/README.md#l0-dev-offline-verification).

| Item | Reviewed value |
| --- | --- |
| Profile and experiment | `L0-DEV`, `PR12-P8-L0-DEV-completion-and-recovery` |
| Artifact source | `671e183d02c2d8c919a423b5029155b4692fc99d` |
| Package / init / kernel | `p3-6593357587330` / `i3-fba726f4cdabe` / `l2-2fcc3f8ea0bac` |
| Recovery | `r3-96e78a2cbcf8a` / `rcv-diag-2`. The blue stage identifies itself as `L0`. |

The installer checks the exact archive and profile against the trusted request. Finish collecting the evidence for this trial before switching artifacts. The [Part 7 download](L0-PART7-PHYSICAL-TEST-GUIDE.md) exercises a separate Linux shutdown experiment.

## Windows preparation

Use the launcher from the [matching Windows checkout](https://github.com/CigThePig/ATM7039S/archive/7711e83a8a84aa01f7ef981e9f98d51403427cf6.zip). Preserve your old `baremetal\card-data` directory and copy it into this checkout if needed. Confirm the original ATM7039S RG35XX is powered off and use only its spare Koriki v1.0 card. If an experiment is installed, first use `ATM7039S-BareMetal.cmd restore`; check all four original boot files and raw-region PASS rows. Cancel any Windows format prompt. Keep USB disconnected during the handheld trial.

Save the intact CI ZIP as `ATM7039S-L0-DEV.zip` in Downloads. From Command Prompt in the repository:

```cmd
ATM7039S-BareMetal.cmd prepare-part3 --profile L0-DEV --package "%USERPROFILE%\Downloads\ATM7039S-L0-DEV.zip"
```

Type the displayed spare drive letter once, after the verified build, backups and planned exit are shown. This confirms both installation and the session. Check that the four files were written and verified, then eject the card in Windows.

## One control and one Linux run

1. Insert the card with the handheld off. Start filming the whole screen and power indicator. Power on, release POWER and then leave it alone. Expect the blue recovery screen, **L0** recovery profile, the expected recovery/build lines and green kernel CRC. The countdown should end in recovery shutdown. Film for another 30 seconds. If normal shutdown and identities are clear, proceed directly to the Linux run.
2. Power on again and release POWER. At **ARMED**, press POWER once for about a quarter-second and release. Expect **R3: STARTING LINUX**, Linux boot text, **ATM7039S-USERSPACE-OK (CP9)** and three heartbeats at roughly 10-second intervals.
3. Film **ATM7039S L0-DEV COMPLETE**, the init and kernel IDs, framebuffer mmap and timer results, and **Linux PMIC shutdown DISABLED**. A visible completion screen is intentionally powered on. Leave it visible long enough to record a few seconds. The experiment stays in this screen waiting for you.
4. Still filming, hold POWER for about ten seconds. Release as soon as restart is apparent and by 15 seconds. Expect the same blue recovery screen. Leave the buttons alone and let recovery shut down. Record 30 seconds after the display and indicator go dark.
5. Once definitely off, run `ATM7039S-BareMetal.cmd restore` in Windows and verify all four boot files and the raw region. Eject and verify normal Koriki boot and shutdown.

A wrong identity or CRC, installation failure, unexplained reset, no Linux progress for two minutes, persistent corruption or failed recovery ends this trial. For a Linux stall with the device clearly powered and no electrical abnormality, preserve the last screen and use the same single reset attempt. Unusual heat, smoke, smell, swelling or uncertain power state means stop, with the card inserted. Never remove the microSD while powered or uncertain. If recovery shutdown fails after reset, the exit route is unqualified. Record the failure and stop. Success here covers only the observed completion state.

## Return the evidence

Keep the original video, preparation and restoration logs, and short notes on four outcomes. Record Linux boot, framebuffer, timer and completion separately under **functional**. Under **diagnostic**, note which IDs and milestones were readable. Under **recovery**, record return to the blue screen, default shutdown and restored Koriki. Under **containment**, record deviations from the plan and anything suggesting unexpected hardware access or loss of control. Use the [outcome states](../../linux/README.md#experiment-record). A readable completion screen and the reset-to-shutdown sequence are the minimum useful evidence for this exit question. Repeat only to resolve a specific missing observation or a reasoned recovery concern.

Put your notes in `observation.txt` in a media folder and package the logs with:

```cmd
ATM7039S-BareMetal.cmd collect --profile L0-DEV --media "%USERPROFILE%\Downloads\ATM7039S-L0-DEV-media"
```

Keep the video separately or add `--include-media` to include a copy. L0-DEV intentionally has no QR export.
