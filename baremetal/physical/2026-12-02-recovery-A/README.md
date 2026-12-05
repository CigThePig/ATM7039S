# OBS-004: recovery qualification experiment A (profile R, r3-072b7b9f1b82a)

Owner-reported physical observations of the first recovery-stage run on the handheld (spare Koriki card). Structured record: [observations.json](observations.json). Investigation and correction: [reports/pr12-physical-recovery-confirmation-investigation.md](../../../reports/pr12-physical-recovery-confirmation-investigation.md).

* **Control (no input): passed.** The countdown ran to 1 s, the magenta "POWERING OFF" banner was partially captured (samples 698, no errors) and the device powered off.
* **Confirmation (one brief press after ARMED): failed.** The screen went yellow "released – arming" with invalid = 1 for about 2–3 frames and then black. CONFIRMED and INERT HALT were not shown.

The videos stay with the owner and were not uploaded. Values above are the owner's readings of extracted frames.
