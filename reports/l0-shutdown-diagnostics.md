# L0 shutdown diagnostics

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

The Part 7 diagnostic configuration is L0. It uses the CPU0 reference zImage, DTB, boot arguments, recovery stage and original boot media path. The larger initramfs contains the versioned CP11 observer, bounded kernel log and failure-only optical export. L1 and L2 compile without the observer. They get new /init build IDs from the shared source change and have no new physical scope.

## Capture timeline

1. CP9 copies up to 16 KiB of the available printk ring through `syslog(READ_ALL)` and collects bounded excerpts from procfs and sysfs. The report distinguishes an unavailable snapshot, a captured retained ring and a tail that appears truncated. It cannot detect records already overwritten before CP9. A kernel that never starts /init cannot produce this export.
2. The three standard 10-second heartbeats run. Their reported Linux uptime and timer IRQ counts are copied to RAM. The ~10-second CP11 countdown still precedes PMIC access. The physical console keeps the countdown on a single line. The early kernel and recovery display can still overlap during console takeover. The supplement cannot distinguish inherited pixels, takeover, panel refresh or exposure effects. No display register or early framebuffer change was made.
3. CP11 records existing gate observations and transport accesses. The original transport handles completion, recovery, write masking and fail-closed progression. There is no QR, printf, storage access, or additional time syscall on each poll.
4. On failure, stop the bus workflow permanently. Capture a final bounded printk tail, assemble the RAM record and show the QR sequence twice if the verified 640×480×32 framebuffer and graphics console are available. After the sequence, show stable failure and register outcomes. Console-only failure is sufficient to continue with the recovery procedure.
5. On physical success, the final EN_S1 request may remove power before the CPU can return. The pre-termination milestones remain available on video. The successful transfer trace and retained boot log cannot be recovered with this configuration after power removal. The simulated-success path constructs the record for offline verification. A pre-termination optical configuration would add encoding overhead and potentially tens of seconds before starting the shutdown attempt. It is deferred so the first comparison stays closer to OBS-007. No export interrupts the protected register sequence.

## CP11 observation and timing

`term_trace.h` wraps the Linux access primitives already used by the unchanged pinned `pmic.c`. It observes one transaction start per CTL store, queued bytes, actual CMD store, the existing write-side CMD read-back, poll count, first/last FIFO status, RX bytes, access-failure address and stock error cleanup. The compiler still produces aligned 32-bit controller accesses and full barriers. The observation is in RAM. Clock samples use Linux CLOCK_MONOTONIC microseconds modulo 2³². The host subtracts modulo that width. Missing time and no measured advance are distinct. A software issue timestamp is not the time of an electrical START. The controller snapshot happens before the end timestamp, and scheduling may widen either interval. The existing transport timeout stays in nominal 24 MHz units with its original poll cap and priority.

New I2C reads are FIFOSTAT +0x20 and STAT +0x08 immediately before CMD, and CMD +0x18 and STAT +0x08 immediately after a deciding RNB/CECB poll. The pinned drivers sample these registers during transactions. The legacy transport explicitly writes RNB to clear it. The reviewed sources do not indicate that reading these status registers clears them. RXDAT remains a consuming read and is never sampled for observation. The final SYS_CTL1 write uses only its original MMIO accesses. Observation read failure does not replace the original transfer return code. A real external abort or stalled MMIO transaction can still prevent software recovery.

Additional reads, barriers, RAM stores and clock calls can change transfer timing. In particular, a pre-command status read can move the eventual CECB poll relative to the controller. The first comparison should use this one diagnostic configuration. A successful shutdown under it could be due to an intermittent fault or an observer effect. It does not establish a correction.

The trace has 112 fixed-size transfer slots. Up to 100 key samples, one identity read, two prerequisite reads and eight termination transfers fit. Saturation preserves the stored prefix and increments an explicit drop count. Gate rows carry the check count and last observed values by phase. The register records preserve the exact masked expectation and measured read-back and leave unattempted values absent. The last printed transfer can be the verification read even when the material anomaly occurred on the preceding write. Use the optical record to inspect both.

No Linux post-failure PMIC read window is included. That would issue controller stores and a new PMIC read command in the state this experiment is trying to characterize. It could overwrite the controller evidence or aggravate a stalled bus. A separate experiment with its own transport prerequisites would be required to justify that intervention.

## Wire and host formats

Existing A7 framing v1, per-frame CRC-32, LZ compression and SHA-256 manifest/trailer are reused with checkpoint 4 and optical profile byte 4. The bounded A7DX v1 container uses its normal per-section CRC-32 and trailer and carries these sections:

| Section | Payload |
| --- | --- |
| OBSV | Experiment and profile, backend, kernel build, reason, heartbeat readings |
| KLOG, KEND | Optional CP9 printk snapshot up to 16 KiB and terminal tail up to 2 KiB |
| USRP | Bounded userspace CPU, memory, clock, framebuffer and kernel report |
| CTHD | Ten little-endian u32 words with schema 1, count, drops, EN_S1 issued flag, boot-log state, simulation flag and row dimensions |
| CTOP | Three 40-byte rows for SYS_CTL0, SYS_CTL3 and SYS_CTL1 |
| CTXF | Up to 112 72-byte rows in issue order |
| CTGT | Seven 24-byte gate summary rows in phase order |

Sizes, masks, framing and presence flags are checked by `tools/diag_record.py`. Section CRC failure, duplicate sections and inconsistent framing are rejected. For an exact Part 7 collection, Windows verifies the requested experiment, userspace and kernel IDs, checkpoint and physical backend. The evidence ZIP includes `shutdown-summary.md`, `export.json`, the raw export, any retained kernel log, frame and verification statistics and the operator note. Preserve the original media separately. Frame CRC and hashes ensure integrity. They do not establish the provenance of media by themselves.

The payload limit is 32 KiB, with at most 54 QR frames and two 850 ms cycles. With a full-length record the display interval is bounded by about 92 s, plus single bounded encoding and console transition. An unsupported framebuffer, failed console mode switch, failed encoding or incomplete recording changes neither the CP11 decision nor recovery qualification. A kernel console mode-restoration failure can leave the last QR visible. Record it and follow the documented timeout.
