# OpenOyster physical validation — 2026-12-12

OBS-016–019. Historical artifact SHA-256 (GitHub metadata): `b75cd4056a276cbeea8ae8afe9c3b45934322e9c0d5fb704e61c723f3f872662`. This identifies the consolidated download, not the individually installed boot files. The original package remains historical evidence, not authorization to repeat MEDIA.

Tested candidate: source `4a28c643ce245388fc730b4e15e6e1cbd67c836c`, consolidated Actions artifact 16476461982, workflow 48681119818. The owner executed all four profiles on the original ATM7039S RG35XX. Evidence consists of the owner's on-device photographs and observations, and the L0-USB diagnostic archive. The owner confirmed that Koriki boots after the final card restoration. The Windows `card-data` preparation/restoration logs have not yet been supplied; do not treat individual intermediate restoration logs as independently inspected.

| Profile | Physical disposition | Principal outcome |
| --- | --- | --- |
| L0-SYSTEM | PASS for executed checks | Integrated launcher and native read-only storage operational; RTC and display timing corrections physically validated |
| L0-SMP | PARTIAL, major functional milestone | Four CPUs online, pinned workers, coherency and parallel computation PASS; timer/IPI group test initially PARTIAL, individual rerun PASS; kernel log PARTIAL |
| L0-USB | PASS for executed checks | USB high-speed device enumeration and read-only Windows diagnostic snapshot validated; 16 automated suite tests PASS |
| L0-MEDIA | FAIL (boot/visible handoff); multimedia checks BLOCKED | Recovery reached STARTING LINUX but no subsequent visible kernel console or launcher; exact cause not established |
| Final Koriki recovery/restoration | PASS (owner report) | Spare card restored; Koriki boots normally |

No new physical attempts are required to document these outcomes. Do not repeat already passing profiles merely to obtain redundant evidence. The results do not authorize merging or assert that the full integrated multicore/multimedia system has been validated.

### OBS-016 L0-SYSTEM — integrated CPU0 environment

Package build `p3-system-4f4f3c0c39725`. The owner described the session as a massive success. Photos establish a working launcher and hardware suite, filesystem utilities and read benchmark on target hardware.

**Automated suite:** PASS 15, FAIL 0, PARTIAL 0, INCONCLUSIVE 0, N/A 8, BLOCKED 0. Four manual checks (controller wiring, Koriki controller rule, speaker and screen) are NOT TESTED, not failures or new manual validation. Driver binding, native CMU, DMA memcpy (16 transfers), SD identification/SCR, TF1 protection, two single-sector reads, 1.7 MiB multiblock reads, three repeated 1 MiB reads, PWM backlight, thermal, soft watchdog, RTC, ADC, display and kernel-log checks all PASS. The log check reports no error-level kernel messages. SMP, audio and USB are intentionally absent from this profile.

**RTC:** PMIC RTC reads and advances; PASS. This physically closes the missing RTC sysfs interface/readback issue observed in OBS-014 for the tested profile. Calendar correctness is a separate matter (see USB snapshot below).

**Display:** the detailed test was run twice and reports PASS. Observed frame period **16,535 µs**, device-tree expectation **16,539 µs**; absolute difference 4 µs (0.0242%, measured ~60.48 Hz). Underflow register 0x00000000; latch timeouts 0. Inherited framebuffer 0x0fc00000, stride 2560; LCDC and DE match the mode. Registers TIM0 0x00002ae0, TIM1 0x01d04c0f, TIM2 0x0010100e. This confirms the corrected clock/timing expectation against OBS-014; it does not establish the L0-MEDIA double-buffer/page-flip path (flip/restore counts zero here).

**Native filesystem and protection:**

- Rescan: `mmcblk0p1` and `mmcblk0p3` already mounted read-only; `mmcblk0p2` no supported filesystem. `SCAN OK mounted=2 failed=0`, exit 0. Do not treat the unsupported partition as a mount failure or attempt to format it.
- Reference verification: `VERIFY PASS ok=33 bad=0 missing=0`; 33 matched, zero failed or absent; 13.2 MiB hashed at 5.23 MiB/s. Includes files inside the mounted Koriki root image.
- `ROTEST PASS checks=20 failures=0`, exit 0. Block-layer read-only flags confirmed for the whole card, partitions and loop device; write opens refused. FAT mounts and Koriki ext4 root image confirmed read-only; ext4 mounted without journal recovery (`noload`/`norecovery`); file creation and read-write remounts refused. These are tested read-only protections, not proof of SD write capability or a full before/after card image comparison.

**Additional owner-run benchmark:** `BENCH OK`, exit 0; /dev/mmcblk0, 58.2 GiB, read-only, O_DIRECT (no Linux page cache).

| Workload | Measurement |
| --- | --- |
| Sequential 4 KiB | 16 MiB / 3.81 s = 4.20 MiB/s |
| Sequential 64 KiB | 16 MiB / 1.58 s = 10.12 MiB/s |
| Sequential 512 KiB | 16 MiB / 1.46 s = 10.95 MiB/s |
| Random 4 KiB, first 1 GiB | 256 reads / 0.28 s = 906 IOPS, 1.10 ms/read |

These are useful native MMC baseline measurements, not a controlled comparison against Koriki. Minor UI defect: the build/profile label overlaps the first results row. No need to re-run the suite for this cosmetic issue.

### OBS-017 L0-SMP — four-core startup, execution and remaining timer issue

Package build `p3-suite-841f3dd63501f`. This is the first successful four-core result in the modern Linux bring-up following the CPU0-only OBS-015 failure. The mailbox/startup correction is physically effective under the tested conditions.

Initial Run all results: PASS 5, FAIL 0, PARTIAL 2, INCONCLUSIVE 0, N/A 16, BLOCKED 0; four manual checks NOT TESTED. Drivers bound, CPUs online, per-CPU execution, coherency and compute PASS. Local timers/IPIs and kernel log PARTIAL.

- CPU enumeration: four CPUs online; a pinned worker executed on every CPU.
- Cross-CPU coherency (detail, runs 2): 400,000/400,000 atomic adds; 16,000/16,000 ring handoffs; zero payload errors. PASS.
- Parallel computation: parallel results equal CPU0 results. PASS. No speedup ratio was measured; correctness does not establish performance scaling.

**Preserve the run-order dependency:** owner reports local timers/IPIs initially PARTIAL during Run all, then PASS when run individually. The detailed individual run (runs 2) reports:

| CPU | TWD ticks delta | Reschedule IPIs (as displayed) |
| --- | ---: | ---: |
| CPU0 | +14 | 3 |
| CPU1 | +15 | 23 |
| CPU2 | +14 | 30 |
| CPU3 | +84 | 31 |

The second run states that local timers tick and IPIs arrive on all CPUs. The initial missing tick/IPI was not localized by the supplied photographs; retain both outcomes rather than overwriting the initial PARTIAL. Scheduling/idle behavior, sampling window and initialization/clock issues are hypotheses, not diagnosed causes.

**Kernel log (runs 2): PARTIAL; 1 error, 3 warnings.**

```
E [    0.000] smp_twd: clock not found -2
W [    0.551] simple-framebuffer fc00000.framebuffer: preferring "memory-region" over "reg" property
W [    0.603] clk: Not disabling unused clocks
W [    0.616] Kernel memory protection not selected by kernel config.
```

Investigate the missing TWD clock resource (ENOENT) and whether the driver falls back to calibration; establish the real timer frequency and why the grouped check is inconsistent. Reproduce or characterize the suite's interrupt test sampling and scheduling offline; avoid simply suppressing the error or relaxing the pass criteria. Cross-reference the L0-USB GIC PPI14 warning, without assuming a shared cause. SMP + peripherals/watchdog remains untested as a combined profile. The isolated four-core startup/coherency success stands independently of the unresolved timer/log issue.

### OBS-018 L0-USB — native high-speed USB and oyster-link physically validated

Package build `p3-system-09870f367e802`. Owner reports massive success and supplied `results-usb.zip` from Windows. The archive was independently inspected: every successful manifest item was present and matched both its declared byte count and SHA-256.

- Snapshot UTC: 2026-12-12T18:46:51Z; protocol 1; profile L0-USB; userspace `os-e377a4f11c62a`; kernel `kn-fdf1c32fa0400` (Linux 6.12.0-atm7039s-system).
- ZIP SHA-256: `97a279de347a847381e1cfb2f828b8c41cfa1a07bd2821949b18ee8d33f1fd03`.
- 23/23 successful collected files verified, 58,093 bytes (includes both raw and formatted kernel logs, not a wire-throughput measurement); `missing_required: []`. One optional item, `/sys/kernel/atm7039s_smp/report`, unavailable with errno 2, expected on CPU0-only profile.
- Read-only protocol advertises hello/ping/read/list/dmesg; Windows collection successful. This does not qualify USB host/OTG, charging management, remote command execution, security against a hostile physical host, throughput, or extended reconnect stress.
- UDC `b0400000.usb`: `current_speed=high-speed`, `state=configured`; `g_serial` gadget. USB 2.0 high-speed negotiated (480 Mb/s signaling, not measured application throughput).
- Glue state: `sps_pg_ctl 0x117701 powered_here 1`; `usbpll 0xf usb3_p0_ctl 0xb7000c23`; `vbus 1 bvalid 1 id 1 softvbus_en 0 softid_en 0`; `ana0f 0x4000 debug_ldo 0x2d91`; `phy_programmed power_on 1 after_reset 1`. Supports successful physical domain/PHY/controller initialization and post-reset programming in this session; teardown/removal not independently instrumented.

**Exported suite:** 16 PASS, 7 N/A, 4 NOT TESTED; no FAIL, PARTIAL, INCONCLUSIVE or BLOCKED. All automated checks ran twice. Required integrated CPU0 drivers, storage, PWM, thermal, watchdog, RTC, ADC, USB, display and log all PASS. The USB test states that a computer enumerated/configured the gadget; greeting written to ttyGS0.

**Additional measurements from exact exported data:**

| Measurement | Observed |
| --- | --- |
| DEVPLL / DEV_CLK | 600 MHz / 600 MHz |
| SD2 source clock / actual card clock | 50 MHz / 25 MHz |
| DMAC / I2C1 clocks | 100 MHz / 100 MHz |
| DMA memcpy | 16 tests, 0 failures; 6106.86 IOPS, 64885 KB/s (dmatest reported units) |
| SoC temperature | 38.581, 36.674, 36.248 °C |
| PMIC ADC | BATV 4072 mV; SYSPWRV 4848 mV; SVCC 3099 mV; VBUSV 21 mV; WALLV 4951 mV; ICTEMP 39.882 °C |
| Display period | 16,538 µs vs 16,539 µs expected, 1 µs difference (~0.0060%); zero underflows |
| Memory snapshot | MemTotal 252680 KiB; MemFree 235492 KiB; MemAvailable 234940 KiB (~229.43 MiB, 93.0% of Linux-visible memory); no swap |
| Snapshot uptime | 393.47 s |

Memory figures are the actual collected snapshot after tests, not a cold-start memory benchmark. ADC values are the suite's observations, not a calibrated electrical measurement or evidence of USB charging qualification.

The snapshot's scan log reports `SCAN OK mounted=3 failed=0` (two FAT partitions plus read-only loop-mounted Koriki ext4 root); /proc/mounts confirms `ro,nosuid,nodev,noatime,norecovery` for the ext4 loop mount. This independently corroborates the L0-SYSTEM storage integration.

**Remaining observations:** suite log PASS, 0 error-level messages, 33 warnings counted (not all are faults). The first warnings include simplefb memory-region preference, `GIC: PPI14 is secure or misconfigured`, unused clocks retained, and kernel memory protection not selected. The GIC warning merits investigation with the SMP timer issue. RTC reads and advances (epoch 1642723124 → 1642723126); date at snapshot 2022-01-21 rather than current date. Readback/advancement PASS does not establish calendar accuracy, persistence or RTC setting. The intentionally read-only RTC driver was not asked to correct the date.

The diagnostic transport replaces routine photographs with machine-readable evidence for this profile. Future profiles can reuse this capability when integration is justified; the current L0-SMP and L0-MEDIA builds do not include it.

### OBS-019 L0-MEDIA — boot/visible handoff failure; recoverable

Package build `p3-system-f9521691ab4f2`. The owner's photo shows the recovery stage reached **R3: STARTING LINUX**, profile L0 Linux, zImage at 00018000. The on-screen instruction states Linux owns the CPU from that point and kernel text should replace the screen when the framebuffer console starts. The owner reports L0-MEDIA would not boot and subsequently explicitly classifies it as failed.

- Last observed state: recovery handoff screen remained visible; no subsequent Linux console/launcher was observed.
- Classification: boot/visible-handoff FAIL. Exact executed instruction boundary, kernel progress, and failing subsystem are unknown. A silent running kernel or failure to update the display cannot be ruled out without independent instrumentation.
- Audio speaker/headphones, jack detection, amplifier cleanup, double-buffer page flipping, scan-out restoration and optional SDL games are BLOCKED/NOT TESTED, not individual functional failures.
- Owner initially suspected optional `openoyster/` folder placement. The reviewed design boots initramfs without it; the folder is intended for optional card-resident applications. SD-root additionally requires the explicit boot argument and marker. Incorrect placement alone is therefore a low-priority hypothesis, not established user error. Whether the failed attempt used a completely absent folder and the exact attempt count are not documented; do not infer a controlled negative result.
- Recovery and final restoration succeeded by owner report: Koriki boots after the card is restored. No permanent hardware failure or loss of the recoverable baseline has been reported.

**Corrective investigation, before another owner test:** compare the exact successful L0-SYSTEM and failing L0-MEDIA artifacts (manifest, kernel image and compressed/decompressed sizes, load/decompression/relocation windows, DTB, initramfs placement, boot arguments, kernel config and linker maps). Check new code paths executed before or during console registration, including framebuffer registration/allocation and audio/PMIC anti-pop/power-up probe sequencing, clock/reset and GPIO/DMA interactions. Distinguish a real kernel stall from framebuffer/console loss using bounded early diagnostic instrumentation. Isolate candidate changes offline, then build the smallest informative recoverable test if hardware evidence remains necessary. Keep optional folder checks separate from mandatory boot validation. No root cause is claimed yet.

**Verification gap:** generic ARM guest tests verified ALSA/userspace and SDL behavior, not the real ATM7039S I2S, PMIC, DMA routing or DE/LCDC. Linked driver-function models exercised selected faults but did not guarantee full target boot/probe integration. Determine which target-only paths, resource dependencies or boot-image constraints escaped the checks; add regression controls against the actual failure mechanism rather than treating passing CI as target boot proof.

### 5. Follow-up and evidence boundaries

- Prioritize L0-MEDIA boot investigation and the SMP timer/clock diagnostic discrepancy, while preserving the proven L0-SYSTEM/L0-USB baseline.
- Review the GIC PPI14 warning, RTC calendar discrepancy, overlapping results text, and development kernel hardening settings in their appropriate scope.
- No additional physical testing requested today; the owner already completed all four planned sessions. Closeout may proceed once the failed MEDIA profile is excluded from the new operator package and CI passes; follow-up correction is separate.
- No physical evidence yet for TF2, SD writes, persistent SD-root, native Linux power-off, GPU acceleration, combined SMP/peripherals or L0-MEDIA playback/page flipping. The owner results supersede the pre-test hardware status only where explicitly observed.
- Source evidence: six L0-SYSTEM photographs (suite, display, rescan, reference verification, protection, benchmark), four L0-SMP photographs (suite, coherency, IRQ/timer detail, log), one L0-MEDIA handoff photograph, owner observations and the USB archive described above. The raw owner files are retained privately and not committed by this closeout; the Windows card-data logs remain outstanding. Preserve these distinctions when promoting findings into the repository observation index.
