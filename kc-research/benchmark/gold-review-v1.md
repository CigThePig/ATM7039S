# Independent gold review of cases.json v1 (sha256 bc337ca4...)

Reviewer: separate agent session (fresh context, read-only, instructed to be skeptical). Verdicts: 1 ERROR (H01), 11 MINOR-ISSUES, 10 OK; ~24 corrections; no unacceptable conclusion found to be supported by the repository.

Corrections applied in v2 (see `cases.json` `revision_log`):
- H01 ERROR: release DTB lists cpu@0 AND cpu@1 (CPU-003, DT-002). Fixed; contradictions.json C-CPU added as a stale trap.
- D04: added physical DMA evidence (OBS-011 DMA completion; OBS-012 N correct through BSEL/DMA0 path in tf1-bench.c).
- D05: MEMRDY=bit 12 qualified as S500-datasheet-derived; added fact that the Linux candidate/bench itself writes the five registers; softened "U-Boot writes 0x28" to "established that U-Boot never writes 0x28 on hardware".
- D06: added RQ2 record; 4080/4280 also start values of successful shutdowns; Part 7 produced no register trace; H-numbering differs between the two reports.
- D07: added MAP-002 (OBS-001 iomem: dwc3 at 0xb0400000+0xcd00 and 0xb040cd00); USB-002 describes stock, not Koriki.
- D09: Tier 2 -> at least Tier 2 (Tier 3 if clocks/PMIC/storage writes).
- D10: OBS-008/009 scope; L0-INPUT D-pad only QEMU-verified; N read via fail-closed device, one LBA.
- D12: added C-CPU and evidence/observations.json as traps.
- H04/H09: added evidence/observations/OBS-001.json; H09 separates early 150452k from MemTotal.
- Noted, not changed: D11's "PR #14" attribution is not recorded in-repo (commit 2bf7d07); gamepad.md:30 stale sentence lies inside an expected-evidence file (recorded as an audit finding).
