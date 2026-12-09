# Direct ADB physical validation record

Stage A is complete across two qualifying Koriki #75 sessions. Stage B1 and B2 completed physically. The owner approved closing Stage B3 on the historical V3 binding evidence. The four private session directories remain the originals. All 92 native stdout/stderr streams across those directories were rechecked against their command-record SHA-256 hashes. The capture checkout was `f8ae4de49d2c2cd240e8e15bd0e5936126bbf056`.

## Direct ADB timeline

Times are Toronto local on December 4, 2026. A host client exit and a target shell exit are distinct records in this legacy transport.

| Session | Physical outcome and provenance |
| --- | --- |
| [03:50 startup attempt](evidence/2026-12-04/A01-startup-timeout.json) | ADB version succeeded. Initial discovery timed out at five seconds before any target shell command. The owner saw and accepted a Defender private-network prompt. |
| [03:57 startup attempt](evidence/2026-12-04/A02-startup-timeout.json) | Same five-second outcome without a second prompt. The existing Windows server log shows both instances trying to acknowledge startup around 5.2 s after discovery launch, after the client pipe was closed. The prompt alone does not explain both attempts. |
| [04:01 identity and CPU information](evidence/2026-12-04/A03-identity-and-cpuinfo.json) | The approved 15 s discovery completed in 5.282 s. Standard Koriki #75 profile, existing UID 0, ordered OF identity and online USB selector matched. The first CPU read returned valid output with double CR before LF on all 44 lines. The live host check rejected the line-ending form. The existing parser accepted a normalized in-memory view and recovered indices 0–3, part `0xc09`, consistent with OBS-001. No raw bytes were rewritten. |
| [04:13 expanded session](evidence/2026-12-04/AB04-expanded.json) | All 32 approved commands ran once. Discovery took 63 ms, consistent with a warm host server. Every selector check matched, and all 64 raw streams verified. The vendor MMC child name `emmc_boot_card` tripped a generic parser pattern. The complete link matched the historical bytes, the host decision was corrected offline, and the next approved step ran without repeating a command. |

At the agreed boundaries, the owner reported an unchanged idle menu, charging indication, and cable and port. The control detects visible anomalies. It leaves data-path timing, rail state, electrical role and hidden software side effects outside the observation. Runtime identity supports the standard profile. Exact hashes of the live card files remain unverified. The separately verified backup is release evidence.

## Exact operations witnessed

All target operations used individual shells against the selected private USB target. The successful capture contains the exact arguments, deadlines, output ceilings, digests, timestamps and outcomes. Output below is grouped by measurement ID without treating the sessions as one capture.

| Measurement | Physically observed command or fixed paths | Provenance and finding |
| --- | --- | --- |
| USB-01 | Host `version`, `devices -l` including the selected USB rechecks | Startup timing and failure observations above. Selector stable on completed run. |
| ID-01 | `uname -r`, `uname -v`, `uname -m`, `id -u` | 04:01 and 04:13, Linux 3.10.37 #75, ARMv7, UID 0. |
| ID-02 | `od -An -v -tx1` separately on `/proc/device-tree/model` and `/proc/device-tree/compatible` | Both sessions. V6C model and ordered `actions,gs705a`, `actions,atm7059a` labels. |
| CPU-01 | `cat /proc/cpuinfo` | 04:01 only. Preserved as a separate CPU observation. |
| CPU-01 | `cat` on `/sys/devices/system/cpu/{possible,present,online}` individually | 04:13, each 0–3. Online is a sample of software state. |
| MEM-01 and ID-03 | `cat /proc/meminfo` and `cat /proc/cmdline` | 04:13. MemTotal 237,548 KiB and selected SD2, SD, console and absent topology-limit arguments agree with OBS-001. Free memory is a time-dependent sample. |
| MEM-02 / MR-007 | Three `od -An -v -tx1` reads of `/proc/device-tree/#address-cells`, `#size-cells` and `memory/reg` under that same tree, and `cat /proc/iomem` | 04:13. 256 MiB from address zero in OF and the visible System RAM resource. |
| STO-01 / MR-009 | `cat /proc/partitions`, `cat /proc/mounts`, `readlink /sys/block/mmcblk0`, `cat /sys/block/mmcblk0/device/type` | 04:13. SD, controller `0xb0238000`, `/boot` on `mmcblk0p1`. Linux number alone carries no controller identity. |
| CPU-02 / MR-005 | `cat` separately on `scaling_min_freq`, `scaling_max_freq` and `scaling_governor` under `/sys/devices/system/cpu/cpu0/cpufreq/` | 04:13. 240,000–1,008,000 kHz, `performance`. This measures configured policy. |
| MR-008 | `cat /proc/modules` | 04:13. Six names and states match OBS-001, including the gauge, DRM and PowerVR. Registration and loading have separate meanings. |
| FB-01 / MR-010 | `cat /proc/fb` and separate `cat` of `/sys/class/graphics/fb0/virtual_size` and `bits_per_pixel` | 04:13. `0 owlfb` and `1 owlfb`, fb0 640×960 virtual, 32 bpp. |

The current [full comparison and hashes](evidence/2026-12-04/AB04-expanded.json) record unavailable fields independently. All those operations support the tested profile and USB-attached idle condition. A future qualification claim still needs the control specific to that operation, provider and firmware.

## Historical B3 closeout

The handoff verified the owner-held V3 capture against the OBS-001 manifest and the original `dmesg.out` (34,922 bytes), device-tree tar, index and IRQ snapshot hashes against the committed items. The DT places ATC2603C at 0x65 below Owl I²C1 `0xb0174000`. The boot log records `atc260x_i2c` probing `1-0065`. Its on/off input ancestry identifies adapter `i2c-1` on that controller, and the subsequent `atc260x-pm` line records the `atc2603c-pm.0` probe. The separate `0xb0170000` error belongs to I²C0. This answers the normal legacy binding question from historical evidence. [Selected OBS-001 extracts](evidence/2026-12-04/OBS-001-selected.json) · [OBS-001 summary](../../evidence/observations/OBS-001.json)

## Recorded outcomes and review corrections

- A01 and A02 remain startup-only partials. The 5 s host client deadline expired before a target shell was dispatched. The retained host log attributes the startup ACK failure to a closed pipe. Target completion is inapplicable, and stopping a client does not settle the server's state.
- A03 remains partial with six skipped steps and its original uncertain/malformed CPU disposition. The offline shape check recovered four processor entries from the complete original stdout after normalizing CR CR LF in a decoded view. The remote exit status remains unavailable.
- AB04 retains its completed status and step 22's original host check. Offline review accepted the vendor child component in the valid link under `b0238000.mmc/mmc_host/mmc0/emmc_boot_card`. The SD type and `/boot` on `/dev/mmcblk0p1` independently constrain the interpretation. The remaining approved work proceeded without a repeat of step 22.

The six linked evidence files are selected projections. The first four use the [direct ADB procedure](README.md) and retain the source session IDs, raw filenames, byte counts, and original hashes. The OBS-001 extracts retain the historical V3 provenance. The binary attribution describes a release-matched offline backup and includes limited textual disassembly for attribution. Redistribution rights for the full vendor image are unverified. The private originals and live USB selector are omitted. [Projection checksums](evidence/2026-12-04/SHA256SUMS) · [Hardware characterization](koriki-75-characterization.md) · [Qualification findings](measurement-qualification-findings.md)
