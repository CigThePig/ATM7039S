# OBS-012 — L0-BENCH integrated controller and TF1 diagnostics (2026-12-07)

Physical observation on the owner's original ATM7039S RG35XX, using the existing Koriki v1.0 spare card. One interactive session covered the controller wiring survey, the Koriki selection rule and three read-only SD variants. This record transcribes the results first reported in the [PR #12](https://github.com/CigThePig/ATM7039S/pull/12) description so that they remain in the repository after merge. It is documentation only. It changes no artifact approvals or hardware code. The prospective comparison is in PR #13's [retrospective](../../../research/adb/computational/retrospective.md#december-7-l0-bench-prospective-predictions-versus-physical-results).

Package `p3-bench-8e9918a752607`, kernel `kb-53014c4fa1983`, userspace `ob-ad2939bba2e35`, recovery `r3-96e78a2cbcf8a`, source `73ce726f3f37ae7d52b36cc834b0bcbcd7d1b5df`, artifact SHA-256 `05623f9b215083be696eeceb9093d4a7cb7081899ecebb9f6458a06cdf97bbfc`. [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/47898237255/artifacts/16096545425) · [tested owner guide](https://github.com/CigThePig/ATM7039S/blob/d0acecfee13637c1a3f1b2f9b70aa6fa57628a0a/baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md) · [tested boot-file hashes](https://github.com/CigThePig/ATM7039S/blob/d0acecfee13637c1a3f1b2f9b70aa6fa57628a0a/baremetal/recovery/approval-request-l0-bench.json) · [offline evidence and pre-test predictions](../../../evidence/linux/part3-bench-review.json).

Tested `uImage` SHA-256 `4cef2af73d4df28a2b99af517a2b7351ed81618dfb113b3cfd0f3d32dd049635`.

## Controller

Raw wiring: **17/22 rows tested, input loss 0**. Five alternative rows intentionally represent duplicate logical controls. The 12 previously working pads and all five C-group pads registered 1 press / 1 release. The five A-group pads read held at the first sample and registered 0/0.

| Control | Inactive A pad | Responsive C pad |
| --- | --- | --- |
| Start | A14 | C21 |
| Select | A15 | C20 |
| Menu | A16 | C7 |
| Vol+ | A20 | C8 |
| Vol− | A19 | C9 |

The Koriki rule selected `drop-A`. The logical controller page showed **17/17 Complete, Held 0, Input loss 0**, every control 1/1. All 17 conventional controls are physically demonstrated on this unit. Not established: the electrical reason the A pads read asserted, idle levels under stock firmware, other board revisions, prolonged use, simultaneous presses beyond observed navigation, and actual volume adjustment.

## TF1/SD2 read-only variants (LBA 4097)

| Variant | Observed result | SHA-256 prefix | SD_STATE before → after |
| --- | --- | --- | --- |
| N: CMD17 without SCR | correct | `0b74b609` | `00040ca8 → 00040c88` |
| D: SCR | SCR `0285808300000000` | — | `00040ca8 → 00041c88` |
| D: CMD17 | unmatched | `62e39b35` | `00041c88 → 00041c88` |
| S: SCR | SCR `0285808300000000` | — | `00040ca8 → 00041c88` |
| S: CMD17 first | unmatched | `62e39b35` | `00041c88 → 00041c88` |
| S: CMD17 second | unmatched | `aebe2b77` | `00041c88 → 00041c88` |

Full digests (visual transcriptions from photographs, not machine exports):

- N: `0b74b6090bb166c54c903ee43bb162059f69ac7c0e657b212803c86834a39ee6` (matches the pre-install host read and reference).
- D and S first: `62e39b353af4a629513e25a3dbb8f5cc7d176bff2c6770beca6814d47d860f22`.
- S second: `aebe2b7792085ee70b9495444ca47054cad94e8356e15841c21eb33b6f152fb6`.

All three variants displayed `result=ok`, which means a completed transfer, not data correctness. N is the first known correct native fixed-sector read under the modern kernel. The post-SCR failure repeats within the session, but neither corrupted digest matches the preregistered December 6 / held-128 predictions. Bit `0x1000` (MEMRDY in prior register research) distinguishes the successful and corrupted end states; this is correlation, not causation. No raw returned sector bytes were captured. No general block-device, multi-sector, write, CPU FIFO or USB qualification is implied.

| Outcome | Result |
| --- | --- |
| Functional | Controller PASS 17/17. SD: N PASS; D and S data integrity FAIL. |
| Diagnostic | PASS for the controller wiring question. SD PARTIAL: sequence dependence shown, mechanism open. |
| Recovery and restoration | PASS (see below). |
| Safety and containment | Read-only storage access; no deviations reported. |

## Host evidence and recovery

The owner confirms Koriki boots and runs. The confirmation and preparation records match the artifact SHA-256 above and the four expected boot-file hashes. Prepare validated the original files, the raw early-region/U-Boot/SFVD checks and the 512-byte LBA 4097 digest with distinct adjacent sectors. Restore's outgoing four hashes match the test package; the restored four files match the Koriki catalogue, boot.scr is absent, and all three raw-region checks PASS. All four archived backup files were independently hashed and match the restored hashes. No dedicated post-test LBA 4097 check, whole-card verification, independent recovery video or separate Koriki shutdown report was supplied.

Logs as recorded: `session-confirmation-20261206-210024-467475.json`, `prepare-20261206-210024-719705.json`, `restore-20261207-190817-749265.json`. The confirmation records Dec 6 21:00:24 EST and the restore Dec 7 19:08:05 EST; the owner reported the trial on Dec 7. This date discrepancy is preserved; the actual preparation time is not independently established.

### Original supplied bytes (SHA-256)

Original attachments are retained privately in the test conversation, not published.

| Evidence | SHA-256 |
| --- | --- |
| Wiring photo `21359.jpg` | `ca1a532aac7e6a439e68df54927c1ab413149026c3c83261cdb7438e2f83804c` |
| Controller photo `21360.jpg` | `7e92d736b4662dd21d65cab684c2409f9ec39dc54b83da65afed25331f3a6fca` |
| Results photo `21363.jpg` | `a466009072543159873ed7e926b6b30f16d38c847a9e4245648a45b3afd7ea3c` |
| SD N `21370.jpg` | `1017e35ea8232a13db42acaf8348d5477c844b42eb4e5fc75b08daf3fb8176e9` |
| SD D `21368.jpg` | `401c4193b0b4eb829716469a5baffed51c5097a015c7ad4f5a794f0623433283` |
| SD S `21369.jpg` | `7b3a636475e1c986c162a124567fb5ad635b542138773adcdc3fe7cee2a3fc35` |
| `card-data(5).zip` | `d76b57a2bcac4230ad2f730583e075518a219bb9b5d14eed80dbcd5e05ce3281` |

## Next

Carry the verified 17-control implementation and interactive bench forward. Investigate the unmatched post-SCR digests and the MEMRDY transition, then prepare a bounded read-only multi-sector / consecutive-read candidate before exposing a block device. Pursue USB separately. No card writes and no unchanged repeat of completed trials.
