# Research coverage and roadmap

Use stage labels as independent evidence indicators. A working diagnostic path does not qualify hardware behavior. A related-source trace remains distinct from released behavior until exact attribution.

| Subsystem | Evidence available | Toolkit stage | Next discriminating step |
| --- | --- | --- | --- |
| Identity and USB | Prior #75 USB/UID result; supplied gadget boot records | Host transport + fixed qualification implemented and simulated | Owner identity trial; attribute released script and daemon separately |
| CPU, SMP and clocks | OBS-001 physical masks/policy; related SCU and clock investigation | CPU software metadata implemented; hardware getters deferred | Compare CPU topology semantics with future verified modern SMP. Establish exact clock paths offline |
| Memory and DRAM | DT range, runtime and separate boot reservation counters | Fixed extent and accounting implemented | Compare physical ownership and reservation lifetime before considering changes |
| Storage and DMA | Legacy SD2 ancestry, two controllers, host numbering and log DMA evidence | Fixed SD2-context metadata implemented; no DMA access | Compare known controller ancestry and error metrics after callback review |
| Display and GPU | Framebuffer metadata and DDK identity, no scanout or acceleration proof | Fixed geometry implemented; GPU diagnostic metadata stays offline | Attribute display buffers and exact provider; qualify graphics only under separate plan |
| PMIC, thermal and I²C | Legacy registration and related callbacks; bare-metal and L0 evidence | Registration and log projection implemented; shutdown offline | Finish exact Part 6 review and provider attribution. No telemetry yet |
| Interrupts and timers | Legacy log registration, L0 heartbeats and IRQ progression | Offline context; live IRQ getter unqualified | Review release formatter hooks and then offline fixtures |
| Input, GPIO and pinctrl | Registered device types and related polled-input source | Registration only | Review driver/provider identities and exact first-open effects |
| Audio, RTC, watchdog and media | Source/boot names and dependency leads | Registration subset only | Attribute exact release callbacks before adding measurement candidates |

The [ADB measurement safety register](safety-register.md) tracks the deferred interfaces and method-level exclusions with stable IDs, evidence grades, attribution gaps and proposed qualification steps. It does not authorize live access.

Part 2 should start with the owner-operated identity and quick validation, then diagnose any legacy transport and parser discrepancies offline. Add stable, versioned provider metadata or a proven software counter one at a time. Add comparison adapters using confirmed artifact formats. Keep the PMIC, battery and thermal paths non-executable until exact attribution and qualification. An agent facade needs effective OS isolation and a separate review. Maintain the CLI's practical progress, privacy and evidence controls as the profile grows.
