# OBS-010 / OBS-011 — L0-GAMEPAD and TF1 read-only trials (2026-12-06)

Physical observations on the owner's original ATM7039S RG35XX, using the existing Koriki v1.0 spare card. Times are local EST from the host JSON logs. This record transcribes the results first reported in the [PR #12](https://github.com/CigThePig/ATM7039S/pull/12) description so that they remain in the repository after merge. It is documentation only. It changes no artifact approvals or hardware code. Both packages stay unchanged as historical experimental controls; no unchanged repeat is requested.

## OBS-010: L0-GAMEPAD (OpenOyster, 17 primary controls)

Package `p3-gamepad-167b8321cd0ed`. [Build source](https://github.com/CigThePig/ATM7039S/commit/35e846b27c23679db09538ee70b59d38f8cc3ef9) · [owner guide](../../recovery/L0-GAMEPAD-PHYSICAL-TEST-GUIDE.md) · [hashes](../../recovery/approval-request-l0-gamepad.json) · [offline verification](../../../evidence/linux/part3-gamepad.json) · [CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/47691985469/artifacts/16006075459).

- Owner photograph: **Tested 12/17, Held 5, Input loss 0.**
- Press/release counts: Up 5/5, Down 2/2, Left 5/5, Right 4/4, A 6/6, B 4/4, X 5/5, Y 4/4, L1 6/6, L2 7/7, R1 7/7, R2 8/8.
- Start, Select, Menu, Vol+ and Vol− showed held with 0/0. The owner reports all five unresponsive.
- The owner reports the interface worked and Up+B returned from Controller. Combination and idle-duration results were not separately reported.
- The five failed primary pins are A14/A15/A16/A20/A19; the release map holds alternates C21/C20/C7/C8/C9. At the time this was a board-layout or pad-state hypothesis, not proof. [OBS-012](../2026-12-07-linux-L0-bench/README.md) later confirmed the alternates on this unit.

| Outcome | Result |
| --- | --- |
| Functional | PARTIAL: 12/17 controls; interactive UI PASS. |
| Diagnostic | PASS: the failing group was isolated to five A-group pads. |
| Recovery and restoration | PASS (see below). |
| Safety and containment | No deviations reported. Linux-side PMIC shutdown disabled. |

## OBS-011: TF1 read-only SD card read

Package `p3-tf1-937fad1fdd24d`, ZIP SHA-256 `45527fe5ba2755bf7aa04afd9c543c8321eabbe229537068393c22558e3f38ea`. [Build source](https://github.com/CigThePig/ATM7039S/commit/6f5f2ff1fed627e7650e48d8fdfae382af0678e2) · [owner guide](../../recovery/L0-TF1-PHYSICAL-TEST-GUIDE.md) · [hashes](../../recovery/approval-request-l0-tf1.json) · [offline evidence](../../../evidence/linux/part3-tf1.json). Linux has no block device or card-write path in this package.

- Photographed log: SDHC/SDXC discovery (RCA=0001); CMD51 SD2 IRQ and DMA0 complete; SCR 8 bytes; CMD17 LBA 4097 started; CMD17 SD2 IRQ and DMA0 complete. The buffer-change and surrounding-poison checks passed for both transfers; the SCR passed its limited structural check.
- Final result: `TF1 RESULT FAIL sector SHA-256 CMD17 (-74)` (EBADMSG). Linux reached `ATM7039S-USERSPACE-OK | L0-TF1 itf1-cceb3dbcace35`.
- The Windows preparation log shows the card's LBA 4097 matched `0b74b6090bb166c54c903ee43bb162059f69ac7c0e657b212803c86834a39ee6` immediately before installation, with distinct adjacent sectors. The handheld digest differs.
- No raw sector payload was captured. DMA completion is not proof of correct payload or coherency. PR #13's [retrospective](../../../research/adb/computational/retrospective.md) later fitted the photographed digest; that fit is retrospective, not a validated mechanism.

| Outcome | Result |
| --- | --- |
| Functional | FAIL at the CMD17 sector hash. |
| Diagnostic | PARTIAL: discovery, SCR, IRQ and DMA completion PASS; root cause of the digest unknown. |
| Recovery and restoration | PASS (see below). |
| Safety and containment | Read-only; no writes enabled. No deviations reported. |

## Recovery and host evidence (both trials)

The owner reports recovery worked and Koriki boots normally. The card-data archive holds separate confirmations, prepares and restores for both trials. Both preparations and outgoing boot files match the pinned package hashes. Both restores report all four original Koriki files matching the catalogue, boot.scr absent, and all three raw-region checks PASS (early region, U-Boot, SFVD). The four archived backup files were independently hashed and match the restored catalogue hashes. The second prepare also confirms the original baseline after the first restore. No dedicated post-test LBA 4097 hash or independent recovery video was supplied; no general shutdown qualification is implied.

| Trial | Local confirmation | Prepare log | Restore log |
| --- | --- | --- | --- |
| L0-GAMEPAD | 20:35:04 | `prepare-20261206-203504.json` | `restore-20261206-203927.json` |
| TF1 | 20:41:52 | `prepare-20261206-204153.json` | `restore-20261206-204827.json` |

### Original supplied bytes (SHA-256)

Original attachments are retained privately in the test conversation, not published.

| Evidence | SHA-256 |
| --- | --- |
| L0-GAMEPAD photograph | `788cb7f6cace4b7329d82ebc5b7410852406cdbad489b0c55ac4a8c4e6b9f217` |
| TF1 photograph | `f601644bae30faea3c9dd44cb1849ef8a8fa615ae6808a85c257e3ae4fbc6543` |
| Card-data archive | `140086fdbb20b6009ae3ad01db5a43c62f308a1345044bc79fb9e954b26b5cb4` |

The TF1 photograph later analysed in PR #13 had SHA-256 `c3f81793…c8b4`, which differs from the value above; it is probably a re-encode, not confirmed.
