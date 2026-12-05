# OBS-007: first physical modern Linux boot (L0), 2026-12-03

**Linux boot and userspace: PASS. Linux automatic power-off: FAIL. Fail-closed termination, hardware reset recovery from the observed Linux failure, and Koriki restoration: PASS. Overall L0 qualification remains incomplete; no further physical execution authorized by this record.**

## Scope and provenance

Original 2022–2023 Actions ATM7039S Anbernic RG35XX, same owner-operated unit as OBS-003–006. Board revision not recorded. Spare Koriki v1.0 card (62,534,975,488 bytes in host logs). Battery-only and USB disconnected were the prescribed conditions; no independent electrical measurement. Sources: owner reports in the test conversation, five supplied screen images, two Windows terminal screenshots and the supplied card-data archive. Full video not supplied or independently reviewed. The owner confirmed the control outcomes, post-Linux recovery and normal Koriki boot/shutdown. Exact wall-clock boot/heartbeat timing, reset-hold duration and rail removal were not independently measured.

- Experiment: `PR12-P4-B-L0-first-physical-Linux`; artifact source `6de7576e3c8b5ccffa17294cb0b3e995878f93a2`; operator repository `5ba1279ccfedbe8e4b6c50a826850f6c8c0c42ac`.
- Package `p3-66fd95f3f73d0`; recovery `r3-96e78a2cbcf8a`, diagnostics `rcv-diag-2`; kernel `l2-2fcc3f8ea0bac`; userspace `i3-afdaf22d24dc8` (artifact identity, not separately visible in supplied frames).
- [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534/artifacts/15643293796), [eight passing CI jobs](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534), [pre-test readiness review](../../../reports/pr12-l0-final-execution-readiness.md).
- Artifact ZIP expected SHA-256 per [inactive request](../../recovery/approval-request-l0.json): `93b49c92a38003cbeea11610098090763c1f12100f06a28d834b2182b2785277`. The physical record independently reconciles host logs and backup bytes, not a new download/audit of the CI ZIP.
- Local owner approval dated 2026-12-03 recorded in preparation log for exact L0 hashes. Repository approvals remain empty; this historic approval does not authorize another execution, L1 or L2.

## Sequence and operator deviations

1. Previous RQ2 card restored to verified Koriki baseline at 01:51:46 -05:00. First independent Windows ZIP-hash command was mistyped as `ertutil` following a pause; no hash result from that screenshot. L0 preparation subsequently succeeded and recorded the approved hashes at 01:58:11.
2. Three attempted power-ons were completely unresponsive, including the power indicator (owner). Owner removed/reinserted microSD and next power-on reached recovery. No independent evidence of the state during the three attempts, contact wear, bootloader execution, or exact cause. An intermittent card/slot or early initialization issue is plausible, not confirmed.
3. First no-input control: recovery screen captured at 12 s; owner confirmed automatic shutdown and off for at least 30 s.
4. Supplementary no-input control, deliberately added after reviewing the unexpected startup anomaly (deviation from the original stop-on-unexpected-startup guide): same card left in place, first-attempt startup and successful control reported by owner. No new screen supplied for this run. Two consecutive successful controls after reseating do not erase the earlier anomaly or prove general reliability.
5. One intentional Linux confirmation. Linux kernel console, userspace hardware report, three advancing heartbeats, CP11 termination and fail-closed error captured. No additional Linux run reported.
6. Owner confirmed that the prescribed approximately ten-second POWER hold returned to recovery followed by automatic shutdown, described as flawless. This extends physical recovery evidence beyond INERT HALT to this particular Linux-created failure state. No separate restart photo or independently timed reset/rail trace supplied.
7. Final restore at 03:16:36 -05:00; all original boot-file and checked raw-region checks passed. Owner confirmed restored Koriki boots and shuts down normally.

## Recovery control screen (21169.jpg)

`RECOVERY STAGE - Linux NOT started - default: POWER OFF`; profile L0; expected recovery/kernel identities; `payload: zImage 1060616 bytes at 00018000, CRC-32 verified`; DTB 03800000 size 4224, initrd 02000000; SoC T0 advancing (24 MHz nominal). Fixed 15 s window, rcv-diag-2. At 12 s: ARMED, 127 samples, bounces 0, too long 0, invalid 0, read errors 0, configuration changes 0. CTL2 0680, read OK, key up, ref 0680, diff 0000, pending 0000, run 0/5.

Startup SYS_CTL0 E0CB, SYS_CTL1 200F, SYS_CTL3 4080. Together with sampled CTL2 0680 these match the manual-start RQ2 control observations. Counts apply to photographed frame, not entire run. Payload CRC confirms stage accepted embedded kernel before execution; not proof of Linux until later observations.

## First physical Linux boot

The kernel and userspace report in 21174.jpg, heartbeats in 21175.jpg and 21176.jpg, plus transitional console in 21179.jpg establish execution well beyond the firmware-backed `init_IRQ` model boundary. The literal CP9 banner itself is not visible in the supplied stills; its execution is supported by the subsequent report and heartbeats from the exact /init program (see [source](../../../linux/initramfs/part3/init.c)). Likewise the transitional frame contains the prior R3 screen underneath Linux text, not a complete independent checkpoint trace.

| Field | Screen observation |
|---|---|
| Kernel | Linux 6.12.0-atm7039s-exp, build l2-2fcc3f8ea0bac; Ubuntu clang/LLD 18.1.3 |
| CPU | processor 0; ARMv7 Processor rev 1 (v7l); implementer 0x41; architecture 7; variant 0x4; part 0xc09; revision 1 |
| Interpretation | Cortex-A9 r4p1, CPU0-only configuration; not multicore qualification |
| BogoMIPS | 1196.85 (not a clock-frequency measurement) |
| Features | half thumb fastmult vfp edsp neon vfpv3 tls vfpd32 |
| DT compatible | anbernic,rg35xx-atm7039s actions,atm7039s |
| Kernel command line | console=ttyS3 console=tty0 clk_ignore_unused rdinit=/init loglevel=8 panic=0 androidboot.dvfslevel=0x705x allenS500=1 androidboot.bootdev=sd boot_dev=sd2 (screen transcription) |
| Hardware label | Generic DT based system; revision 0000; serial all zeros |
| MemTotal / MemFree / MemAvailable | 255132 / 253492 / 250492 kB (Linux KiB units); about 249.15 / 247.55 / 244.62 MiB |
| Buffers | 0 kB |
| Clocksource / clockevent | timer / owl_tick |
| Framebuffer | 640x480 mmap ok |

### Transitional Linux kernel console (21179.jpg)

Overlapping recovery and Linux text with clipped/saturated characters. Reliable partial transcription only; not a complete dmesg. Readable fragments include `printk: legacy console [tty0] enabled`, `Calibrating delay loop... 1196.85 BogoMIPS`, `CPU: Testing write buffer coherency: ok`, `Spectre V2: workarounds disabled by configuration`, `pid_max: default: 32768 minimum: 301`, mount and mountpoint cache hash tables, static identity map setup, `devtmpfs: initialized`, `futex hash table entries: 256`, `DMA: preallocated 256 KiB pool for atomic coherent allocations`, `clocksource: Switched to clocksource timer`, `Unpacking initramfs...`, `workingset: timestamp_bits=30 max_order=16 bucket_order=0`.

Readable later lines: simple-framebuffer fc00000.framebuffer prefers "memory-region" over "reg"; framebuffer at 0xfc00000, 0x12c000 bytes; format a8r8g8b8, mode 640x480x32, linelength 2560; Console switching to colour frame buffer device 80x30; `fb0: simplefb registered!` at approximately 0.156 s kernel time. This matches the reconstructed 1,228,800-byte inherited framebuffer. The coherent DMA allocation pool is not evidence of actual DMA transfers or general DMA coherency. CPU write-buffer check is not a comprehensive cache test. Overlapping text may be inherited pixels or a capture/refresh artifact; exact cause unverified.

### Timer and scheduler observations

| Beat | Kernel-reported uptime (s) | Cumulative timer-irqs | Delta |
|---|---:|---:|---:|
| 1 | 10.40 | 135 | — |
| 2 | 20.41 | 233 | 98 |
| 3 | 30.43 | 332 | 99 |

All three marked advancing. Interval deltas 10.01 and 10.02 kernel seconds; physical delivery of timer interrupts, scheduler progress, and sustained userspace execution demonstrated. Do not infer oscillator accuracy, configured periodic frequency, or clock calibration from these counts alone; independent video timing not yet available. L0 does not contain the L1/L2 checkpoint patch or full QR evidence path.

## CP11 failure and containment

Final screen 21176.jpg:

```text
==== CP11 TERMINATION (reviewed PMIC power-down, diag-2 sequence) ====
backend: atm7039s (/dev/mem O_SYNC mapping of I2C1 and the CMU gate register)
automatic power-off in 10 s ... 1 s
[   40.490102] atm7039s-init: CP11 power-down sequence initiated
CP11: power-down sequence initiated (SYS_CTL0 wake sources, SYS_CTL3 S4, SYS_CTL1 EN_S1)
SHUTDOWN FAILED - NOT RETRIED: SYS_CTL3 write/verify failed: stopped before EN_S1
SYS_CTL0 0xe0cb>0xe04b  SYS_CTL3 0x4080>0x4080  SYS_CTL1 0x0000>0x0000
SADDR 0x00ca  CTL0 0xe0cb  CTL1 0x200f
No further PMIC command will be sent. Keep USB disconnected. Record this screen
and follow the operator guide's hardware recovery procedure.
[   40.522521] atm7039s-init: termination failed (not retried)
```

SYS_CTL0 changed as verified; SYS_CTL3 did not show the required change; SYS_CTL1 transition fields are unattempted placeholders, not measured zero values. Separate CTL1 diagnostic 200F is visible. About 32.4 ms of kernel-reported time between initiation and failure. Based on reviewed source, termination stopped before EN_S1 and did not retry. This is evidence of intended fail-closed software behavior, not independent electrical tracing of every bus transaction. Device remained on until hardware recovery.

| Comparison | OBS-005 bare-metal failure | OBS-007 Linux failure |
|---|---|---|
| Failed step | SYS_CTL3 write/verify | SYS_CTL3 write/verify |
| Reported values | 42A0 > 42A0 | 4080 > 4080 |
| EN_S1 attempted | no | no |
| Retried | no | no |

Same failure class across execution environments with shared transport; identical root cause is **not** established. A hypothesis requiring specifically 42A0 is weakened. Stale/premature CECB completion, delayed PMIC visibility, stale readback, bus-level loss and Linux-specific timing/access behavior remain open. L0 failure text does not expose per-transfer controller flags, so it cannot distinguish which internal read/write/verify stage failed. No automatic retry or delay is justified merely by this record. Successful recovery following this failure demonstrates one Linux-state reset/reload/default-power-off route, not arbitrary kernel hangs or universal reliability.

## Host archive reconciliation

Archive SHA-256 `0f8bf6c1d6a8ee6435b90134c5dc39cfcd174e0e943424e2ef52bdce102d9491`; ZIP member CRC validation passed. Contains ten JSON logs and four original Koriki backups. Original archive, firmware bytes, local paths and photos with reflections are not published; retain original-byte hashes and derived observations. Existing historical logs retained in OBS-006; the newly supplied four relevant logs are:

| Log | Local time (-05:00) | Result | Original bytes SHA-256 |
|---|---|---|---|
| prepare-20261202-131334.json | Dec 2 13:13:34 | RQ2 profile R prepared | 4cf50b1326536ed78326cc7b8bcf3917ee98843c8c632ee18e606c5ef5825fdd |
| restore-20261203-015155.json | Dec 3 01:51:46 | restored | 4d034300830d0ae09a4dc98df62e4a9f8246487ceae3301f3ca05065d5e2b5e7 |
| prepare-20261203-015812.json | Dec 3 01:58:11 | prepared: profile L0 | 78a6a05959e423fe578e2ca38f3b721c379ed796b9ba4c6ad6c76904983add9f |
| restore-20261203-031643.json | Dec 3 03:16:36 | restored | aa7eceb4c47259d0171bd1299e862d6b981d860ae43ed993e3e27760cce7a3ff |

The previously missing supplementary RQ2 preparation log records local R approval, package rq-4ec4cb1f55fbc, recovery r3-96e78a2cbcf8a, uImage 867f2fcba4961e647690cd8f7e0b634e99b4b09325c4ec7649659d5b8b1df27e, successful preparation and raw checks. The Dec 3 initial restore independently records that exact outgoing uImage. This closes the supplemental installation-log gap in [OBS-006](../2026-12-02-recovery-RQ2/README.md); it does not add screen or timing evidence.

All four L0 hashes in the pinned request equal the preparation approval, intended files, actual card_files_after, and final restore boot_files_before:

| File | L0 SHA-256 |
|---|---|
| uImage | 4ab50f6e50b59c27a9bd533746833f6ec6356f3852ab092128f82bf18521f785 |
| ramdisk.img | 32d105b7ba67e411d5a38fe19984acba8bac4a0f491606060de8e07a678c9a78 |
| kernel.dtb | 790d968c1ce3d844cf581e4f0a7c4dc34c8d6aafa4a0252f5f65e64655ae2e0b |
| uEnv.txt | a6ccc69c41275fe0ca9d5daa3ea730460caee67904d79c1b9784a8d5e34665c1 |

No persistent alteration detected between installation and final pre-restore check; cannot exclude transient card errors. Final restore classified uImage as part3-L0, other three files as differing from Koriki (expected before restore), then restored and verified all. Both restore after-checks and L0 preparation baseline checks passed, including boot.scr absent. All three raw checks passed (catalogued early region, catalogued U-Boot, SFVD present). No full-filesystem comparison performed.

Independently calculated original backup SHA-256 values match both restore after-checks and L0 preparation baseline:

| Backup | Bytes | SHA-256 |
|---|---:|---|
| uImage | 5541472 | 1b792401ae06904c85441a07f7e3b7fe32e80aef2a85211ef529fefee461f174 |
| ramdisk.img | 3818481 | a64bfd03833d7b748dc4ef8121c3c8245c244993c3fccb97880cfa889ff788a9 |
| kernel.dtb | 28111 | ad4b8b4dd98fbb95bde8854ff0bd9c2e870c3c0c21f27be0122c741f36686f0f |
| uEnv.txt | 121 | 1dd2ae2422c8d611a5e3fe3960fc5a37f050152f49bf5ec5160dc989a1297d4a |

Terminal log SHA-256 differs from actual Windows CRLF file bytes; replacing CRLF with LF before hashing reproduces printed hashes exactly for initial restore (`6d936ad8ce0ffe084f5454296630ea92c022226ee15b6041fc29835f76c0c6e4`) and final restore (`423d0b8c47f8c222bb6b3d732d0f6dc702590f3575dd89ce98c3b69b96ecdb80`). Tooling issue: hash persisted bytes or explicitly identify canonicalization in future. No corruption indicated.

### Supplied image fingerprints (original supplied bytes, not published)

| File | Evidence | SHA-256 |
|---|---|---|
| 21169.jpg | L0 control screen | f54b76ea24c9240f4228f347ac8873c90afa93e21179bf30261912a18a34281b |
| 21174.jpg | Linux hardware/userspace report | 0d35b442f92baaf1710d2f24c56a644aa9a766789b92dfc5d9cd525065d9cf7b |
| 21175.jpg | Heartbeats and countdown | 76fcbfd412b53ccb09392d429569b865977b70c001e80b29b08e429b7b8a5a1a |
| 21176.jpg | CP11 failure | 33e99fb2a488d5220d55aa183c4b44f9d9f9273b53f44dcecf80127e7a81f83b |
| 21179.jpg | Transitional Linux console | 5817b79ba59b6964dbf4795c0b6d9b9e796eb324035eef2f471dbb5899902aac |
| final restore terminal screenshot | Host restoration output | b462f9967ad05938e371728d77145758b50b10b3995c80b120a7037a854bb169 |

## Disposition and next work (proposed, not approved)

- Physical boot of unmodified Linux v6.12 kernel in minimal single-core configuration, with project initramfs and inherited firmware initialization, is demonstrated on one original ATM7039S RG35XX. No claim of first worldwide, native independent bootloader, full OS, multicore, GPU, audio, SD/MMC, native display or generalized hardware qualification.
- L0 automatic shutdown remains a blocker for progressing to L1/L2. Preserve the exact tested artifact and failure evidence; keep PR draft and repository approvals empty. No repeat execution of the old L0 artifact.
- Investigate shared I2C/PMIC transport with explicit hypotheses and fault-injection tests. Compare bare-metal, vendor and mainline transport behavior and capture per-transfer controller state and timestamps in Linux without expanding PMIC writes or weakening termination gates. Distinguish read, write, completion and read-back failures. Do not add blind retries or speculative writes; separately review any changes to the shutdown sequence.
- Improve diagnostics: retain early Linux kernel logs, readable paginated output, explicit build/checkpoint identities, controlled framebuffer transition and bounded optical QR export where appropriate (L2 infrastructure exists, but no L2 execution approved). Preserve wall-clock video timing if supplied; manual camera exposure may improve capture without changing payload timing.
- Investigate intermittent early startup separately, initially with non-invasive evidence, avoiding repeated reseats/power cycles as an uncontrolled experiment.
- Correct host log hash serialization mismatch. Reproducibly build and independently verify any corrected L0 package, preserve fail-closed controls, obtain fresh exact-hash owner approval and qualify via no-input control before one intentional Linux execution.
