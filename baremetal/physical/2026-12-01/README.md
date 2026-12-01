# First physical bare-metal execution: 2026-12-01

**Execution: PASS (one original RG35XX). Shutdown: FAIL (intended long-press stop method). Restoration: PASS (checked boot files).**

## Provenance

- Device: project owner's original ATM7039S RG35XX; board revision not recorded.
- Reviewed payload revision: `95f513cdc6d882215c166f7f73b8fea57e07c4f7`.
- Spare Koriki v1.0 card; recorded capacity 62,534,975,488 bytes.
- Preparation: 2026-12-01 02:03:18 EST; [sanitized prepare log](prepare-20261201-020318.json).
- Restoration: 2026-12-01 02:15:24 EST; [restore log](restore-20261201-021526.json).
- Image SHA-256: `47afebfd94a2a8abef70a8729d383af97897c89938df7847ff34ae64bd1bb6f9`.
- Operator supplied a photograph (original retained in the conversation, not included in this repository record). Visible pattern matches the expected border, top-left white square, RGB bands and centered checkerboard; no obvious geometric distortion.
- Battery level, cable status, TF2 occupancy, observation duration, and exact power-off timing were not reported. Do not infer them from the operator guide.

## Physical observations

The operator reported that the Koriki backdrop appeared first, followed by the diagnostic pattern approximately one second after power-on (estimated, not instrumented). No unusual heat was observed. Holding the power button for at least ten seconds restarted the device instead of powering it off. The operator removed the microSD card while powered and subsequently shut the device down successfully. The card was returned to the computer and restored. No repeat run is established.

## Evidence and interpretation

All 18 recorded PASS entries across the two logs passed: five initial boot-file checks, three pre-test raw checks (early region, U-Boot and SFVD), five pre-restore checks, five post-restore checks. The diagnostic image hash before restoration matches both the manifest and the prepared card image. The original kernel was restored to SHA-256 `1b792401ae06904c85441a07f7e3b7fe32e80aef2a85211ef529fefee461f174`. The recorded partition layout and other checked boot-file hashes match; no corruption detected in checked files. The raw boot region was not rechecked after the run, and no full card/filesystem integrity scan was performed.

The observation demonstrates independent payload execution using the original boot chain and supports the programmed framebuffer address, 640×480 geometry, stride, RGB channel order and persistence of inherited scanout on this unit. It does not independently measure the handoff registers, cache state, every pixel, full DRAM capacity, or prove independent initialization of DRAM or display hardware. The early Linux simple-framebuffer channel is now a stronger candidate, not yet a demonstrated Linux console.

## Shutdown anomaly and next gate

The payload masks exceptions, writes the framebuffer, completes a barrier and spins; it does not initiate reset, access storage, or implement power control. The reason for restart on a long press is unknown. Investigate vendor shutdown code, PMIC, button/reset routing and watchdog state offline. The observed recovery is not qualification of powered card removal: electrical behavior and any inherited controller activity are unmeasured. Do not repeat the physical diagnostic or authorize new bare-metal hardware testing until a reviewed safe stop/recovery method is established. No new hardware action is requested.

## Publication note

Local directory paths in the preparation log have been replaced with placeholders; all other logged fields are preserved. The restoration log is reserialized without field changes. Original logs and photo remain with the operator.
