# OBS-008 / OBS-009 — Part 7 shutdown and L0-DEV completion (2026-12-05)

Physical observations on the owner's original ATM7039S RG35XX, using the existing Koriki v1.0 spare card and PR #12 checkout 7711e83a8a84aa01f7ef981e9f98d51403427cf6. Times below are local EST (UTC−05:00), taken from host JSON logs, not inferred from video. This record is documentation only; it does not change artifact approvals or hardware code. Historical OBS-005, OBS-006 and OBS-007 remain unchanged.

## OBS-008: Part 7 instrumented Linux shutdown

Package `p3-1cddbf2db531e`, init `i3-bc85e77c5668b`, kernel `l2-2fcc3f8ea0bac`, recovery `r3-96e78a2cbcf8a` / `rcv-diag-2`, diagnostic format `l0-cp11-1`. [Exact archive](https://github.com/CigThePig/ATM7039S/actions/runs/47074635275/artifacts/15704734591); source checkout `56d6c6181edf4df19aad58ef64faa849b1e37329`; [review](../../../reports/l0-shutdown-diagnostic-verification.md).

- Installed from clean Koriki; owner confirmation recorded at 02:29:42. Battery was initially depleted (owner suspected Koriki standby) and charged before testing. Exact state of charge and electrical conditions were not measured.
- No-input recovery control shut down properly (owner report).
- Linux run 1: reached userspace and shut down automatically, remained off. Owner believed timer heartbeats advanced; camera failed to record adequately. No photographic timer counts for run 1.
- Linux run 2: deliberate additional run for missing camera evidence, beyond the original one-run guide, using the same installation. The owner reported successful automatic shutdown again. Whether a separate second no-input control was performed is not explicitly confirmed. No separate installation or confirmation log for this repeat.
- Photograph 21283.jpg directly shows CPU0, board/SoC compatible strings, boot_dev sd2, inherited framebuffer mmap OK, three advancing timer heartbeats and CP11 using the atm7039s backend, with five seconds left in the countdown. The photo precedes the actual power-down; the latter is owner-reported, not an electrical rail measurement. No failure QR export, and no transfer trace from either successful shutdown.
- Restored at 03:41:45. All four original files and raw checks passed; owner confirmed normal Koriki boot and shutdown.

| Outcome | Result |
| --- | --- |
| Functional | PASS: two owner-observed Linux boots and automatic shutdowns; run 2 userspace, framebuffer and timer progression photographed. Run 1 timer progression provisional. |
| Diagnostic | PARTIAL: fault did not reproduce; no transfer-level failure evidence. |
| Safety and containment | No unexpected behavior reported in the successful runs; the fail-closed failure branch was not exercised. |
| Recovery and restoration | Default recovery control PASS (owner report); restoration and normal Koriki operation PASS. Manual failure recovery not needed or tested in these runs. |

## OBS-009: L0-DEV completion and exit

Package `p3-6593357587330`, init `i3-fba726f4cdabe`, kernel `l2-2fcc3f8ea0bac`, recovery `r3-96e78a2cbcf8a` / `rcv-diag-2`. [Exact archive](https://github.com/CigThePig/ATM7039S/actions/runs/47464073501/artifacts/15910114065); source `671e183d02c2d8c919a423b5029155b4692fc99d`.

- Installed after verified Koriki restoration; local confirmation at 03:44:49.
- Owner reported that the test worked. Photograph 21285.jpg directly shows the exact init/kernel IDs, L0-DEV COMPLETE, userspace PASS, framebuffer mmap PASS, timer PASS, and Linux PMIC shutdown DISABLED. The displayed kernel-log milestones are at 30.462598, 30.465717 and 30.468818 seconds.
- Owner's overall successful test report supports the prescribed manual POWER reset, recovery and default shutdown outcome, but no separate reset sequence recording, individual timing, recovery-screen ID or explicit no-input control observation was provided. Do not infer arbitrary-hang recovery or universal shutdown reliability.
- Restored at 04:09:42, all four original files and raw checks passed; owner confirmed the restored card works in the handheld.

| Outcome | Result |
| --- | --- |
| Functional | PASS: photographed completion, framebuffer and advancing timer; Linux PMIC shutdown disabled as designed. |
| Diagnostic | PASS for the photographed completion question; no transfer diagnostics expected. |
| Recovery and restoration | Owner-reported successful test/exit; exact reset sequence not independently captured. Host restoration PASS; restored Koriki operation owner-confirmed. |
| Safety and containment | No deviations reported; no fault-injection or new electrical measurement. |

## Screen transcription and comparison

| Measurement | OBS-008 run 2 | OBS-009 |
| --- | --- | --- |
| CPU architecture/variant/part/revision | 7 / 0x4 / 0xc09 / 1 | 7 / 0x4 / 0xc09 / 1 |
| MemTotal (KiB) | 255132 | 255132 |
| MemFree (KiB) | 253420 | 253508 |
| MemAvailable (KiB) | 250428 | 250508 |
| Clocksource / clockevent | timer / owl_tick | timer / owl_tick |
| Framebuffer | 640x480 mmap ok | 640x480 mmap ok |
| 10.40 s timer IRQs | 135 advancing | 135 advancing |
| 20.41 s timer IRQs | 233 advancing | 232 advancing |
| 30.43 s timer IRQs | 331 advancing | 331 advancing |
| Final visible stage | CP11 countdown (5 s remaining) | L0-DEV COMPLETE |

Part 7 additionally shows ARMv7 Processor rev 1 (v7l), BogoMIPS 1196.85 and features half thumb fastmult vfp edsp neon vfpv3 tls vfpd32. These are software-reported metadata, not frequency or oscillator calibration. Timer increments are 98/98 and 97/99 respectively. No obvious regression in these sampled metrics; not a general performance comparison.

## Host evidence reconciliation

Both supplied ZIPs pass member CRC validation; all common entries are byte-identical. The second archive contains the first plus the new L0-DEV preparation, confirmation and restoration logs. Independently hashed backup files match the catalogued restored files. For each profile, all four intended, approval, installed and outgoing pre-restore hashes agree; baseline, post-restore and raw-region checks all PASS (early region, U-Boot, SFVD present; boot.scr absent as expected). Pre-restore differences from Koriki for the three experimental files are expected. No full-filesystem or transient-error claim.

| Boot file | Part 7 SHA-256 | L0-DEV SHA-256 |
| --- | --- | --- |
| uImage | 4ab50f6e50b59c27a9bd533746833f6ec6356f3852ab092128f82bf18521f785 | same |
| kernel.dtb | 790d968c1ce3d844cf581e4f0a7c4dc34c8d6aafa4a0252f5f65e64655ae2e0b | same |
| uEnv.txt | a6ccc69c41275fe0ca9d5daa3ea730460caee67904d79c1b9784a8d5e34665c1 | same |
| ramdisk.img | b93e552ffca4b7ace3fac61b300558961ab2b846256a02672ac8fcc6aa04854d | c89fbadf65c89b597929d545ee8c4dd4c7c00f87c597961d577256adfc1a287f |

Archive hashes recorded by installer: Part 7 `328ccd2c93263767fde28969eb76365dffd8a297192396c435cc1229c038bc80`; L0-DEV `b713904819d248cdc83437e92484a49d14e3e6cf90787f3544395455a4c24df3`. These match the respective trusted requests. Original downloaded artifact ZIP bytes were not separately provided in today's uploads.

### Original supplied bytes (SHA-256)

Original archives, local paths, firmware backups and photos (including reflections) are retained privately, not published. The following hashes identify the supplied evidence.

| Evidence | SHA-256 |
| --- | --- |
| card-data(2).zip | 2208d653d79e00d9f6ccd858b982ce8f529ab8d24f389d750d581cb151ebba8a |
| card-data(3).zip | af6b507360579aa19556b37aad6a037f140154ce39dede68ab0a5a298019b647 |
| 21283.jpg | 46e092be281d5055ac86590c242379104570cac9ea660e3c072284b9ada518ef |
| 21285.jpg | 85170c3ee7fb2051b69d21e9b784b6046a9c6374b2b11f312b950df7fed2765c |
| prepare-20261205-022942.json | 7b3a9c30a8e43889d9582d78a69475c81af38529a710a898b53e669b79775c3b |
| session-confirmation-20261205-022942.json | 1c8d7e25128e51db2116d2be4790820ab767cb82c65a923f8bb7b000e13e174b |
| restore-20261205-034156.json | 1d92982e6d5bf31770c44a1e8456b5e246d4927ce937dc078453654a0ee9b64b |
| prepare-20261205-034449.json | a4f4702723792c938ad273d9c01b2f67d846dc52d06b3be701156c8e25f41abe |
| session-confirmation-20261205-034449.json | 7cb3dc1cd15117b7e914f2a4562c23dc0a6cc26ef44a8c16bdc83e02332ea486 |
| restore-20261205-040948.json | a9e0470d92a9f5918d05dae812cd087f7a8914cd2719a9696c6ce8f578b61643 |

## Shutdown comparison and engineering disposition

[Historical failing L0 to Part 7 source comparison](https://github.com/CigThePig/ATM7039S/compare/6de7576e3c8b5ccffa17294cb0b3e995878f93a2...5501593fc5f3cd8e7e2793e2ccf7fe4d7ee7c417), [observer code](https://github.com/CigThePig/ATM7039S/blob/5501593fc5f3cd8e7e2793e2ccf7fe4d7ee7c417/linux/initramfs/part3/term_trace.h), [Part 6 hypothesis matrix](../../../reports/l0-sys-ctl3-investigation.md).

OBS-007 reported SYS_CTL3 4080 -> 4080 (expected 0080); bare-metal OBS-005 reported 42A0 -> 42A0 (expected 02A0). Both stopped before EN_S1. Part 7 preserves the shared pmic.c transport, identity and release gates, SYS_CTL0/SYS_CTL3/SYS_CTL1 order, masks and verification, completion criteria, and no-retry behavior. The kernel, DTB, uImage and boot arguments are unchanged; the ramdisk changed. The observer reads FIFOSTAT and STAT immediately before command issue, reads CMD and STAT after the deciding poll (before consuming RXDAT on reads), timestamps transfers, records bytes and poll counts, and classifies operations. Extra status snapshots are suppressed for the final SYS_CTL1 write command. The raw MMIO access barriers remain; extra reads and timestamps can alter timing and ordering. Other logging and console changes also alter execution. The final power-removing write has no measured read-back.

The two successful runs are evidence that the instrumented implementation can power off the device. They do not establish that instrumentation fixed the fault, nor quantify reliability. Potential observer effect, stale/premature completion, delayed target visibility, stale RX data, initial state differences and ordinary intermittency remain hypotheses. No successful-run trace survives shutdown and no new failure trace exists. Do not add speculative delays/retries or claim a root cause.

**Owner-directed next development direction (proposed, not implemented):** preserve the Part 7 instrumented shutdown functionality for deliberate end-of-session shutdown from persistent interactive userspace, rather than automatic termination after heartbeats or permanently removing the capability. Retain the exact L0-DEV no-PMIC baseline as a fallback, with its reviewed recovery route. Preserve fail-closed checks and failure export, use a deliberate shutdown trigger separate from gameplay inputs, and reassess I2C ownership before enabling a native driver; never run competing direct-MMIO and kernel ownership paths. Validate the changed integration proportionately and do not implicitly authorize new artifacts. Log naturally occurring shutdown outcomes, including exact build/profile, condition and failure evidence if available; investigate a recurrence when it can inform a correction. This is not a controlled reliability study.

Close the current dedicated L0 physical-testing phase; no more standalone repetitions are planned absent a concrete regression or actionable question. Prioritize gameplay input and a visible interactive button-test UI, then read-only storage and useful userspace. Keep verification proportional to actual changed behavior and hardware risk. A robust release sys-off path remains a separate objective. No implementation or approval changes are made by this record.
