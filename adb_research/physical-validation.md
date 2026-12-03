# First owner-operated physical validation plan

Status: offline-verified candidate. This plan requires fresh owner authorization. PR #12 and all other firmware experiments stay separate. The purpose is to validate bounded transport and typed capture on the previously identified original RG35XX with the standard Koriki v1.0 build #75, existing USB ADB and existing UID 0. No software installation or device changes are part of the plan.

## Preconditions and stop conditions

- Verify the checkout and reviewed commit. Use the owner-approved spare Koriki reference configuration. Confirm the same cable and port, the correct running system, the expected USB-powered context and that the unit is stable. Close other ADB clients and disconnect unrelated ADB targets. Keep the device in its existing working state.
- Review the approved registry and confirm the scope **identify, then quick only**. The quick plan collects CPU masks/proc CPU metadata, memory accounting and projected boot arguments. Verify trusted local ADB 1.0.41+ and Python 3.11+. Keep USB and power unchanged. The ADB client may start a local ADB server if one is absent. It never requests daemon elevation or server restart.
- Stop on ambiguous target, changed identity, unavailable boot guard, abnormal device behavior, uncertainty about remote completion, cancellation, a cap or timeout. Preserve partial results. Do not reconnect or retry automatically. Do not change boot media, USB role or settings to make the candidate pass.

## Sequence

1. From the reviewed checkout, double-click ATM7039S-Research.cmd and choose **1 Identify**. Review the plan before entering the owner confirmation phrase shown by the launcher. Supply the trusted ADB executable path if needed. The exact expected identity is Linux 3.10.37 build #75 SMP PREEMPT, armv7l, UID 0 and the RG35XX model plus both Actions compatible strings. USB product identity on its own is insufficient.
2. Save the host output directory. Use offline **12 Inspect** or the CLI validate command. An expected result contains two successful identity items, one typed audit per probe, no exported serial or boot UUID, and a complete manifest. Stop on any other result.
3. Under the same approved conditions choose **2 Quick** and explicitly confirm again. USB and boot identity are re-established for the new session. Expect five successful items. CPU masks will normally show four cores, boot metadata should report the known SD2 runtime, and MemTotal should be consistent with the Koriki baseline. Legitimate runtime metric changes are evidence to review rather than a cause inferred by the tool.
4. Validate and compare against the offline OBS-001 projection, and record the device behavior, closeout, Windows ADB version, elapsed time, conditions, reviewer and scope. The local capture contains no raw logs. Export selectively only after checking the output and obtaining any needed evidence publication approval.
5. A comprehensive passive capture is a later decision. If the initial session is insufficient, report the exact unsupported operation and stop. Do not fill the gaps with ad-hoc commands.

Command-line equivalent for the owner after reading and approving this plan:

```powershell
python -m adb_research identify --owner-confirm "APPROVE KORIKI S0"
python -m adb_research capture quick --owner-confirm "APPROVE KORIKI S0"
python -m adb_research validate "C:\path\reported-by-the-tool"
```

Add --adb followed by the absolute trusted adb.exe path if discovery fails. The exact phrase records a local operator confirmation. It is not a cryptographic privilege grant or a substitute for separate scope review.
