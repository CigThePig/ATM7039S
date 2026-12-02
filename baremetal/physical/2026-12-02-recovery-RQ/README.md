# OBS-005: recovery qualification run RQ (profile R, r3-4fab1e8c876d1, rcv-diag-1)

Owner-reported physical observations of the corrective recovery image `49f113eb…` (package `rq-91293d36db673`). Structured record: [observations.json](observations.json). Investigation: [reports/pr12-intermittent-pmic-shutdown-investigation.md](../../../reports/pr12-intermittent-pmic-shutdown-investigation.md).

* **Control 1 (no input): shutdown failed, safely.** The stage stopped with `SHUTDOWN FAILED - NOT RETRIED` / `SYS_CTL3 write/verify failed: stopped before EN_S1`, `SYS_CTL3 42A0>42A0`. The displayed `SYS_CTL1 0000>0000` is the never-attempted third step, not a register value. Countdown frame: CTL2 `0A80`, 198 samples, no read errors or configuration changes.
* **Control 2 (no input, repeat): apparent automatic power-off** (operator report; the POWER OFF screen was not seen).
* The starting conditions of both runs and the recovery between them were not recorded.
* Menu option 7 closed the command window; `ATM7039S-BareMetal.cmd prepare-recovery` worked.

The photographs and videos stay with the owner and were not uploaded. Digits other than those above are not transcribed because they were not confirmed against the original image.
