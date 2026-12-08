# What we can learn over ADB on the original RG35XX

This audit covered all 47 entries in the original ATM7039S ADB safety register. It added four distinct hazards and catalogued 22 research opportunities or boundaries for future measurements. It used public source, pinned project evidence and the original Koriki v1.0 archive, including independently verified Linux #75, its device tree and selected shipped modules. All work was offline. The historical hardware evidence is for one owner unit with an unrecorded PCB revision.

| Audit outcome | Original entries |
| --- | ---: |
| Substantiated | 10 |
| Substantiated with qualifications | 27 |
| Partially substantiated | 4 |
| Corrected | 4 |
| Unresolved | 2 |
| **Total** | **47** |

## Findings that change the research plan

- **A thermal temperature read can start real hardware work.** The shipped Owl reader changes the thermal controls, takes five samples under a mutex, and has a readiness loop with no local deadline. If the sensor never reports ready, losing the ADB command may leave the driver waiting. [Thermal analysis](measurement-safety-research.md#thermal-and-hwmon)
- **The suspected FIFO test is real.** The shipped gauge module's test read inserts two fake samples and removes one item, then can return an empty response. OBS-001 recorded that module loaded. The test's exact live path and whether it was ever invoked were not recorded. [Gauge evidence](measurement-safety-research.md#power-supplies-and-pmic)
- **Useful power readings can become reasonable once their initialization condition is known.** The shipped battery, USB and wall getters have a shared startup wait and count. Many reported values then come from stored charger state. Battery current/voltage use micro-units, while wall and USB voltage use millivolts in the inspected code. Status and charge type are derived from stored state. A USB host connection or zero volts in one field cannot independently establish what is powering the unit. The exact non-perturbing witness for the startup gate remains open. [Power analysis](measurement-safety-research.md#power-supplies-and-pmic)
- **Use the CPU's configured policy for the first comparisons.** The getter labelled actual/current can reconcile a mismatch and queue work. #75 additionally has a caller-dependent branch that halves the displayed driver value. The stored frequency-policy fields are more appropriate for control baselines, and a separate method is needed for true physical rate. [CPU and timing](measurement-safety-research.md#clocks-cpu-and-timing)
- **Known source and shipped code are close in specific places.** We found shipped binary support for examples such as RTC bus-backed reads, watchdog open, and generic IRQ-counter formatting. The public Owl tree remains a partial model for the product kernel. #19, later Koriki, stock and GarlicOS have distinct provenance. Familiar names and Linux versions alone cannot transfer safety conclusions. [Firmware attribution](measurement-safety-research.md#firmware-attribution)

The four additions are [power-supply uevent aggregation](safety-register.md#sr-048), [persistent PMIC tag diagnostics](safety-register.md#sr-049), [CPU performance counter sessions](safety-register.md#sr-050) and [runtime PM time accounting](safety-register.md#sr-051). They range from a read that calls several provider getters to a timing read that merely updates software accounting. The evidence supports different concerns for each.

## What the earlier tests established

V3 OBS-001 collected 42 of 45 items successfully under #75. It pinned a meaningful software baseline including four Cortex-A9s, 256 MiB in DT/resource descriptions, SD2 boot ancestry, framebuffer geometry, modules, and a kernel log snapshot. It did not observe ADC, direct PMIC or frequency-getter effects. The reported ordinary ADB session establishes a compatibility reference, while the two toolkit Identify attempts produced no usable identity or hardware data. Their raw remote streams are missing. The errors do not identify a handheld fault. [Physical evidence](measurement-safety-research.md#history-and-comparability)

PR #12's record confirms that the experimental 6.12 system reached userspace and received timer interrupts. In the historical L0 trial the software accepted a SYS_CTL3 write followed by a read returning the same old value, then correctly skipped the final EN_S1 step. An earlier bare-metal RQ trial had a similar signature at a different starting value. RQ2 also had seven observed shutdown successes using a qualified recovery path. The failures could still involve stale/premature completion, stuck or undelivered command, stale receive data, delayed target visibility or another controller/PMIC boundary condition. The related S500 data sheet documents CECB as already set at reset, strengthening the case for checking command progress as well as the completion bit. The observed PR head documented better diagnostics but no new qualifying shutdown outcome. [Shutdown investigation](measurement-safety-research.md#shutdown-implications)

## Where to start

1. Run one separately approved direct ADB baseline on the known spare Koriki card. Verify host ADB and USB selection, then check kernel/OF identity, CPU masks and memory. Preserve raw output on the host and record the physical conditions. This tests direct transport and baseline comparability with only a few narrow reads. [Stage A](measurement-qualification-plan.md#stage-a)
2. Review existing Koriki logs first. If the relevant boot lines are missing, one controlled snapshot and exact I²C/PMIC binding links can identify what normal #75 uses. These clues help compare the legacy IRQ-driven driver and the L0 polling transport while leaving power telemetry deferred. [Stage B](measurement-qualification-plan.md#stage-b)
3. Use the existing PR #12 source and diagnostic records to distinguish controller completion and FIFO explanations. Any later electrical or shutdown evidence belongs to its own authorized study. USB-connected ADB cannot establish battery-only power-off, PMIC electrical ACK, or rail removal. [PR #12 priorities](measurement-qualification-plan.md#stage-d)

The independent research was performed offline before its publication in PR #13. The publication covers the documentation and validation of its structure. [Integration guide](INTEGRATION.md)
