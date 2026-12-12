# Physical observation index

| Record | Date | Session and observed outcome |
| --- | --- | --- |
| [OBS-001](../../reports/v3-first-hardware-capture.md) | 2026-11-27 | Owner-operated Koriki V3 capture on the original RG35XX. |
| [OBS-002](../../baremetal/physical/2026-12-01/README.md) | 2026-12-01 | First bare-metal payload drew the expected pattern. Long-press stop failed and the checked boot files were restored. |
| [OBS-003](../../baremetal/physical/2026-12-01/diag2-results.md) | 2026-12-01 | diag-2 recorded 667 measurements, exported them optically and powered off. Koriki booted after restoration. |
| [OBS-004](../../baremetal/physical/2026-12-02-recovery-A/README.md) | 2026-12-02 | Experiment A counted down and powered off by default. Confirmation did not show INERT HALT. |
| [OBS-005](../../baremetal/physical/2026-12-02-recovery-RQ/README.md) | 2026-12-02 | RQ stopped at a SYS_CTL3 write/verify failure on the first run and powered off on repeat. |
| [OBS-006](../../baremetal/physical/2026-12-02-recovery-RQ2/README.md) | 2026-12-02 | RQ2 showed fresh confirmation and restart from INERT HALT. The owner reported seven automatic shutdowns. |
| [OBS-007](../../baremetal/physical/2026-12-03-linux-L0/README.md) | 2026-12-03 | L0 booted Linux 6.12. Automatic Linux shutdown stopped at SYS_CTL3, then recovery powered off. |
| [OBS-008](../../baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md#obs-008-part-7-instrumented-linux-shutdown) | 2026-12-05 | The owner reported two successful Part 7 shutdowns. The original failure mechanism remains unresolved. |
| [OBS-009](../../baremetal/physical/2026-12-05-linux-L0-part7-and-dev/README.md#obs-009-l0-dev-completion-and-exit) | 2026-12-05 | L0-DEV reached its completion screen. The owner reported a successful exit, and restoration was verified. |
| [OBS-010](../../baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-010-l0-gamepad-openoyster-17-primary-controls) | 2026-12-06 | The OpenOyster controller test registered 12/17 controls. The UI worked. |
| [OBS-011](../../baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-011-tf1-read-only-sd-card-read) | 2026-12-06 | TF1 passed discovery, IRQ and DMA completion, then failed the CMD17 sector digest. |
| [OBS-012](../../baremetal/physical/2026-12-07-linux-L0-bench/README.md) | 2026-12-07 | L0-BENCH verified 17/17 controls. TF1 read the correct sector without SCR and returned corrupted data after SCR. |

| [OBS-013](../../baremetal/physical/2026-12-09-openoyster-suite/README.md) | 2026-12-09 | L0-NATIVE: 10/10 PASS; native post-SCR reads match. |
| [OBS-014](../../baremetal/physical/2026-12-09-openoyster-suite/README.md) | 2026-12-09 | L0-PERIPH: 8 automated PASS, RTC FAIL, display PARTIAL; manual scanout flip PASS. |
| [OBS-015](../../baremetal/physical/2026-12-09-openoyster-suite/README.md) | 2026-12-09 | L0-SMP: CPU0 booted; secondary CPU startup FAIL. |

| [OBS-016](../../baremetal/physical/2026-12-12-openoyster/README.md) | 2026-12-12 | L0-SYSTEM: 15 automated PASS, no FAIL/PARTIAL; RTC advances, display 16535 vs 16539 us, 33/33 reference files, 20/20 read-only checks, native benchmark 4.20/10.12/10.95 MiB/s. |
| [OBS-017](../../baremetal/physical/2026-12-12-openoyster/README.md) | 2026-12-12 | L0-SMP: Four CPUs online, per-CPU execution, 400000 atomic adds and 16000 handoffs with no errors, parallel compute PASS. Initial timer/IPI PARTIAL; individual repeat PASS. Kernel log PARTIAL (smp_twd: clock not found -2). |
| [OBS-018](../../baremetal/physical/2026-12-12-openoyster/README.md) | 2026-12-12 | L0-USB: 16 automated PASS; UDC high-speed/configured; Windows oyster-link snapshot, 23 verified files/58093 bytes, no missing required files, 0 kernel errors. Display 16538 us; RTC advances, date incorrect. |
| [OBS-019](../../baremetal/physical/2026-12-12-openoyster/README.md) | 2026-12-12 | L0-MEDIA: FAIL: last visible screen R3 STARTING LINUX, no visible Linux console/launcher. Playback/page flip/SDL blocked. Owner reports final restored Koriki boots. |

## Machine-readable evidence

The [observation ledger](../observations.json) covers OBS-001 through OBS-019. Each record links to its supporting evidence and describes its limits. [Evidence relations](../relations.json) link preliminary reviews to recorded outcomes and point readers to newer findings.

Capture-summary records require an authenticated live-device capture. Capture script version 3 uses `format_version` 2 and records whether its capture is authenticated, partial or quarantined. Physical-record entries use the linked owner trial and artifact hashes as evidence. `python tools/research.py validate` checks the backing evidence for each record type.
