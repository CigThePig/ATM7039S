# ADB measurement safety register

Measurement safety register for the original ATM7039S RG35XX. Scope is standard Koriki v1.0 Linux 3.10.37 #75 unless an entry names another comparison. Original SR-001–047 remain stable. SR-048–051 are additions. Cross-firmware applicability is limited to provider evidence. This register records proposed scope and completed offline research. Physical authorization and qualification are independent. [Pinned original register](https://github.com/CigThePig/ATM7039S/blob/8b0961041ffaa6e27cf62881f78d44ab209689df/adb_research/safety-register.md) · [Full audit and source index](measurement-safety-research.md)

## Evidence and qualification

| Grade | Meaning |
| --- | --- |
| R | Related-source demonstrated. An identifiable implementation contains the described action or side effect; release equivalence is separate. |
| D | Documented deferral or offline boundary from the project. |
| H | Hazard hypothesis with a described mechanism or uncertainty. |
| P | Policy, authorization, evidence-integrity or privacy scope. |
| B | Confirmed relevant call path, field or operation in identified shipped bytes. Runtime binding and outcome remain separate. |
| F | Recorded physical observation, or labelled owner report where originals are unavailable. No generalization beyond the recorded method and conditions. |
| U | Upstream implementation evidence when used without related vendor or shipped equivalence. |

The disposition is an independent operational decision. **Defer** means an exact callback, condition or approval remains unresolved. **Outside passive research** includes active measurements, broad access and privacy/control boundaries. **Candidate** describes scoped research usefulness. An interface can have more than one evidence grade. No entry asserts that ADB caused permanent damage or that successful execution physically qualified a provider. The [positive register](measurement-register.md) and [roadmap](measurement-qualification-plan.md) define narrow experiments.

Consequences are scoped to the named operation and conditions. Normal reference counts, formatting and locks may be minor. A stuck firmware wait, destructive or consuming path, reset, or PMIC transaction can have materially greater impact. Without exact provider evidence, reversibility and recovery remain open. Loss of evidence or published private data may be irreversible even when hardware is unaffected. An effect may precede any output, and transport silence cannot show that it did or did not happen.

## Current operating scope

The [direct ADB registry](measurements.md) defines the reviewed operations and limits. The [first session](physical-validation.md) gates the baseline on identity and requires explicit approval for each session. The [research catalogue](measurement-register.md) and [staged qualification plan](measurement-qualification-plan.md) document additional candidates for later review. Proposals require exact provider attribution, bounded commands, independent controls and a reviewed change to the measurement specification before admission. Other firmware profiles remain offline until separately reviewed.

Preserve SR identifiers, pin sources and record remaining uncertainty when updating this register. See the [shutdown dossier](shutdown-report.md) for PR #12 and the [integration and provenance notes](INTEGRATION.md) for how the research fits the direct ADB workflow.

## Changes from the original

- B75 binary evidence now supports specific thermal, battery, USB/wall, RTC, watchdog, interrupt, graphics and diagnostic paths. Shipped module proof resolves the identity of the battery FIFO test and supports GPU open behavior. Recorded V3 presence of the gauge module does not record a test read.
- Corrected SR-004, SR-008, SR-039 and SR-045. Battery status/charge type is derived from stored state after the common gate. The “actual” CPU frequency getter can reconcile policy state and applies a caller-dependent transformation. Direct reviewed ADB and session bookkeeping supersede the retired code-registry and UUID lease restriction. The complete audit includes material qualifications to other IDs.
- New current-scope entries cover power-supply uevent fan-out, PMIC persistent-tag debug reads, CPU performance event sessions and runtime-PM accounting reads. The aggregate, persistent-store, performance-event and accounting mechanisms are separately traceable.

## Index

| Range | Scope |
| --- | --- |
| [SR-001–008](#sr-001) | Priority thermal, power and CPU-frequency callbacks |
| [SR-009–029](#sr-009) | Deferred subsystem reads and narrow alternatives |
| [SR-030–041](#sr-030) | Methods and operational restrictions |
| [SR-042–047](#sr-042) | Data minimization, transport and firmware scope |
| [SR-048–051](#sr-048) | New, independently described mechanisms |

| ID | Interface |
| --- | --- |
| SR-001 | [Thermal-zone temperature](#sr-001) |
| SR-002 | [ATC260x gauge test_kfifo](#sr-002) |
| SR-003 | [Battery voltage/current/capacity/temp/present/online/health/technology](#sr-003) |
| SR-004 | [Battery status and charge_type](#sr-004) |
| SR-005 | [USB power-supply properties](#sr-005) |
| SR-006 | [Wall power-supply properties](#sr-006) |
| SR-007 | [PMIC/ADC live telemetry](#sr-007) |
| SR-008 | [cpuinfo_cur_freq](#sr-008) |
| SR-009 | [Other thermal and cooling-device attributes](#sr-009) |
| SR-010 | [Hwmon contents](#sr-010) |
| SR-011 | [Clock-tree diagnostics and other rate getters](#sr-011) |
| SR-012 | [GPU clock and PowerVR diagnostics](#sr-012) |
| SR-013 | [GPU device nodes](#sr-013) |
| SR-014 | [Regulator state and diagnostics](#sr-014) |
| SR-015 | [I²C adapter and client attributes](#sr-015) |
| SR-016 | [DMA controller/driver state](#sr-016) |
| SR-017 | [/proc/interrupts and IRQ diagnostics](#sr-017) |
| SR-018 | [Hardware timers and direct counter diagnostics](#sr-018) |
| SR-019 | [GPIO value and provider attributes](#sr-019) |
| SR-020 | [Pinctrl diagnostics](#sr-020) |
| SR-021 | [Input event and joystick devices](#sr-021) |
| SR-022 | [Framebuffer node and driver-specific attributes](#sr-022) |
| SR-023 | [Audio/codec nodes and diagnostics](#sr-023) |
| SR-024 | [RTC nodes or RTC-backed attributes](#sr-024) |
| SR-025 | [Watchdog nodes and attributes](#sr-025) |
| SR-026 | [Media accelerator nodes and vendor ioctls](#sr-026) |
| SR-027 | [Debugfs, vendor procfs and unreviewed sysfs](#sr-027) |
| SR-028 | [Storage/MMC diagnostics](#sr-028) |
| SR-029 | [Power key, wake sources, USB role, backlight and power domains](#sr-029) |
| SR-030 | [Direct physical memory and /dev/mem](#sr-030) |
| SR-031 | [Raw MMIO and bulk register snapshots](#sr-031) |
| SR-032 | [Raw I²C and manual register reads](#sr-032) |
| SR-033 | [Blind I²C scans and bulk bus dumps](#sr-033) |
| SR-034 | [PMIC register dumps](#sr-034) |
| SR-035 | [Raw block devices and on-device imaging](#sr-035) |
| SR-036 | [Recursive virtual-file content reads](#sr-036) |
| SR-037 | [Log clearing, consuming and following](#sr-037) |
| SR-038 | [Polling, retries, parallel commands and host deadlines](#sr-038) |
| SR-039 | [Arbitrary privileged commands and unreviewed paths](#sr-039) |
| SR-040 | [Mounts, modules, services, ADB restart, writes/uploads](#sr-040) |
| SR-041 | [Hardware settings, register writes and power transitions](#sr-041) |
| SR-042 | [Ordinary files on writable mounts](#sr-042) |
| SR-043 | [SD CID, serial, CSD, manufacturing date](#sr-043) |
| SR-044 | [Raw boot args, logs, DT, MAC, serial, UUID and stderr](#sr-044) |
| SR-045 | [Boot UUID](#sr-045) |
| SR-046 | [USB transport and host selector evidence](#sr-046) |
| SR-047 | [Other firmware profiles](#sr-047) |
| SR-048 | [Power-supply uevent aggregate read](#sr-048) |
| SR-049 | [PMIC pstore_dbg persistent fields](#sr-049) |
| SR-050 | [CPU PMU perf_event_open and counter sessions](#sr-050) |
| SR-051 | [runtime_active_time and runtime_suspended_time](#sr-051) |

### SR-001

**Thermal-zone temperature** · Substantiated with qualifications · R/D/B\
**Risk** Hardware, locking, unbounded wait, observer effect\
**Disposition** Provider-mediated active read; defer

The Owl callback starts sensor sampling and writes control/status under its mutex. The #75 inner reader reproduces five iterations and a readiness loop with no local deadline. A non-ready sensor can stall the caller and other users; own alarm/status interaction is possible. No time limit on ADB proves exit.

**Impact and observation** Potentially blocking and state-changing if readiness fails. Detect only via attributable kernel/physical evidence, since timeout may leave the mutex held. Recovery was not tested.

**Follow-up** Identify the actual zone, callback registration, and status ownership. Firmware logs and the DT suffice for first-pass thermal discovery. [Technical evidence](measurement-safety-research.md#thermal-and-hwmon).

### SR-002

**ATC260x gauge test_kfifo** · Substantiated · D/R/B\
**Risk** Destructive observation, shared software state\
**Disposition** Unsuitable for passive research

The shipped module's show callback enqueues two synthetic samples, dequeues one, peeks, and prints. It can return zero bytes after all this. The normal capture/filter uses the same FIFO, and the diagnostic doesn't take that workflow's lock at its entry. Occupancy affects the amount of change.

**Impact and observation** Can silently change the next filtered samples and consume one prior entry. A zero-byte read is possible. Exact recovery of consumed evidence is unavailable.

**Follow-up** Module, DT node, startup load request and historical Live module status are confirmed; exact runtime attribute binding is unrecorded. No physical attempt is needed. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-003

**Battery voltage/current/capacity/temp/present/online/health/technology** · Substantiated with qualifications · R/D/B\
**Risk** Initialization wait, shared state, stale data\
**Disposition** Conditionally suitable after a proven steady-state gate; presently deferred

#75 corroborates the shared uninterruptible completion call, mutex, increment, and third-call flag clear. Subsequent branches read stored fields or constants. Battery online duplicates presence. Capacity can be -99; exposed values are asynchronous and do not prove charge or rail state.

**Impact and observation** Usually completion/bookkeeping rather than a hardware effect, but a pre-completion call can hang. Cache staleness has no per-value timestamp, and flag changes may be invisible to the caller.

**Follow-up** Find a non-perturbing initialization witness. Limit any later scope to named fields and record raw units, provenance, and obvious invalidity. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-004

**Battery status and charge_type** · Corrected · R/D/B\
**Risk** Initialization wait, synthetic interpretation\
**Disposition** Conditionally suitable after the same gate as SR-003

The reviewed helpers derive both values from stored condition/phase fields. #75 inlines the logic and shows no new transaction on either branch. Status can say Charging on external power by policy; it cannot demonstrate charge current. Phase conventions are provider-specific.

**Impact and observation** Same wait as SR-003. A plausible string can hide stale state without any recoverable timestamp.

**Follow-up** Use only for software policy after attribution and steady-state proof; corroborate current independently if required. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-005

**USB power-supply properties** · Substantiated with qualifications · R/D/B\
**Risk** Initialization wait, state confounding, units\
**Disposition** Defer getter; registration/type scoped separately

The #75 wait/count path and cached voltage/OTG zero and online classification are present. Zero can be a deliberate sentinel-like policy output; USB-adapter-as-AC can move the online report to wall. No direct ADC on these two getter branches.

**Impact and observation** Early wait may persist after host timeout. Physical VBUS and policy output can disagree; independent cable/role evidence discriminates.

**Follow-up** Use only an exact property with the initialization gate. Record cable, host, role and classification separately. See SR-048 for aggregation. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-006

**Wall power-supply properties** · Substantiated with qualifications · R/D/B\
**Risk** Initialization wait, state confounding, units\
**Disposition** Defer getter; registration/type scoped separately

The #75 wait/count path, cached millivolt field and policy-based online status are present. Wall online can describe a classified USB charger. The field is neither a calibrated rail measurement nor a same-instant pair with USB.

**Impact and observation** Early wait may persist after host timeout. Reversing normalization is possible when raw fields/units are preserved.

**Follow-up** Resolve gate, cached update cadence and external power classification offline. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-007

**PMIC/ADC live telemetry** · Substantiated with qualifications · R/D/H/B\
**Risk** Bus activity, conversions, driver interactions\
**Disposition** Active telemetry; defer per channel

The #75 auxadc_dbg callback loops through translated channels. Related helpers take an AUXADC mutex, do regmap/I²C, may run channel-specific preparation, and use a special ICM path. Register reads and ADC triggers differ by channel. No blanket clear-on-read finding.

**Impact and observation** Bus/ADC activity can run before output and can overlap normal monitoring. Exact wait and recovery depend on the provider/transport.

**Follow-up** Trace named channel through translation/preparation and actual PMIC access. Use historic samples for first-pass comparisons. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-008

**cpuinfo_cur_freq** · Corrected · D/R/B\
**Risk** Software synchronization, possible provider register read\
**Disposition** Defer the actual-frequency getter and provider diagnostics. With separate Stage B approval, CPU-02 covers only `scaling_min_freq`, `scaling_max_freq` and `scaling_governor`. The separate `scaling_cur_freq` field is outside CPU-02.

#75 calls __cpufreq_get, with mismatch-triggered transition reconciliation and queued work. Its Owl getter goes through clk_get_rate, with a conditional recalc branch and rate-cache updates. A release-specific game-mode check also affects the show result. No physical frequency counter was identified.

**Impact and observation** Mismatch reconciliation can change kernel state after return. The displayed rate may still look plausible. Provider and caller context are needed to detect misleading output.

**Follow-up** Resolve clock flags and game-mode interpretation. For configured policy use MR-005. A measured frequency requires a separate reference. [Technical evidence](measurement-safety-research.md#clocks-cpu-and-timing).

### SR-009

**Other thermal and cooling-device attributes** · Substantiated with qualifications · D/H/R\
**Risk** Provider-dependent effects, interpretation\
**Disposition** Admit reviewed metadata only; defer live states

Type/registration is separable from trip, mode and cooling state. Related Owl and cpufreq cooling ops expose stored trip and cooling fields in some getters; read effects need exact provider mapping. Governor/state stores are separate.

**Impact and observation** A fixed metadata read is low-impact when provider confirmed. Cooling or trip interpretation and reversal of any provider side effect depend on the exact attribute.

**Follow-up** Determine exact zone and cooling binding; never infer an ADC read from the mere presence of a thermal name. [Technical evidence](measurement-safety-research.md#thermal-and-hwmon).

### SR-010

**Hwmon contents** · Substantiated with qualifications · D/H/R/B\
**Risk** Bus transactions or conversion, naming ambiguity\
**Disposition** Name or fixed class metadata candidate; values deferred

The #75 ATC260x hwmon show_value calls translated AUXADC; name is a separate getter. The live class/index and its registration require confirmation.

**Impact and observation** Snapshot error or new bus transfer can be invisible to the user. A name-only result cannot detect a preceding sample or establish channel units.

**Follow-up** Prefer fixed metadata. Channel scope and units must be reviewed independently. [Technical evidence](measurement-safety-research.md#thermal-and-hwmon).

### SR-011

**Clock-tree diagnostics and other rate getters** · Substantiated with qualifications · D/H/R/B\
**Risk** Provider register reads, locking, cache mutation\
**Disposition** Offline clock tree; defer blanket live clock reads

Related clock summary recurses under the prepare mutex and prints stored rates. A separate NOCACHE getter can recompute a subtree; cached/derived rates, enable counts, and effective clocks represent different things. A gated block can still have a nominal rate.

**Impact and observation** Locking or recalc can perturb latency and cache state. A stored rate remains available after output and has no independent physical frequency check.

**Follow-up** Base comparability on provider, parents, gate/clock definitions, exact callback and clock configuration. Never infer a live waveform from a printed rate. [Technical evidence](measurement-safety-research.md#clocks-cpu-and-timing).

### SR-012

**GPU clock and PowerVR diagnostics** · Partially substantiated · D/H/R/F\
**Risk** Provider-dependent effects, wake/measurement integrity\
**Disposition** Offline module, DT and logs first

Observed DDK/revision identify driver lineage and the offline ET_REL binds a compatible and ABI. The related source contains multiple configurations. Clock/diagnostic provider side effects are not attributable from DDK equality.

**Impact and observation** Diagnostic access and power consequences remain unresolved. Existing module and log evidence can be preserved independently of execution.

**Follow-up** Map exact module fops/proc entries and live binding before considering direct readings. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-013

**GPU device nodes** · Substantiated with qualifications · D/H/R/B/F\
**Risk** Open/ioctl lifecycle, driver/buffer ownership\
**Disposition** Unsuitable for passive research

The shipped DRM open waits on a PVR initialization condition via schedule and can allocate per-file state. No local timeout is evident in that branch; the matching related source checks for signals. Open alone is not proof of GPU rail activation; ioctl and mapping are distinct actions.

**Impact and observation** A blocked wait or private allocations are plausible on open. No local timeout was found in the relevant branch. Close may release software state once open succeeded.

**Follow-up** Prefer driver registration, module metadata and known logs. Driver API investigation requires separate scope. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-014

**Regulator state and diagnostics** · Substantiated with qualifications · D/H/R\
**Risk** Bus I/O, locking and configuration interpretation\
**Disposition** Defer provider getters; use bindings

Framework show operations can dispatch get_voltage/is_enabled and take regulator locks. ATC260x providers may reach regmap. Consumer counts and requested voltage do not prove rails are energized or measured voltages.

**Impact and observation** Effects range from query overhead to live bus access. A returned voltage code cannot serve as a rail witness. Exact recovery is provider-dependent.

**Follow-up** Map regulators and consumers from offline FDT/source and historical logs. Trace particular op, regmap cache/volatility, and clock dependencies. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-015

**I²C adapter and client attributes** · Substantiated with qualifications · D/H/R/B\
**Risk** Ownership, lock/wait and transaction effects\
**Disposition** Fixed names/driver links candidate; defer provider callbacks

Registration/link lookup can be separated from active provider reads. Related Owl normal transfer enables/configures controller and uses IRQ completion; bus transactions can block and adapter lock is shared. A device name or IRQ count establishes no ACK.

**Impact and observation** Normal transfers can delay other clients. Names and binding can be inspected without transaction evidence.

**Follow-up** Bind controller, adapter and client addresses; keep DT/registration distinct from electrical activity. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-016

**DMA controller/driver state** · Unresolved · D/H/R\
**Risk** Transfer ownership, MMIO and status semantics\
**Disposition** Defer raw/provider reads; use ownership metadata

Owl sources show channel programming and interrupt handling, but no exact shipped passive debug interface was established. Ack/write semantics in an ISR do not prove read-clear on the same register. Sampled idle channels do not establish future quiescence.

**Impact and observation** Effects are unknown without exact provider. Timeout or unexpected transfer result could be delayed, and a raw read may leave no causal trace.

**Follow-up** Use historical resources and IRQ associations. Require a named callback/register and semantics before hardware work. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-017

**/proc/interrupts and IRQ diagnostics** · Substantiated with qualifications · D/R/B/F\
**Risk** Snapshot consistency, lock time, optional callbacks\
**Disposition** One-shot conditional candidate for #75

#75 prints per-CPU software counts and may invoke irq_print_chip under IRQ-descriptor lock. Static GIC and Owl GPIO tables in #75 have a null print hook; the generic regmap/PMIC path requires a separate runtime chip check. Additional chips/modules and CPU changes remain possible. OBS-001 returned a complete item.

**Impact and observation** Expected cost is formatting and brief descriptor lock holds on reviewed chips. Hook attribution and counts need separate evidence for each active provider.

**Follow-up** Review exact active IRQ-chip set and collect once; distinguish Linux IRQ, hwirq, CPU and action. Raw pending/ack access remains out of scope. [Technical evidence](measurement-safety-research.md#clocks-cpu-and-timing).

### SR-018

**Hardware timers and direct counter diagnostics** · Partially substantiated · D/H/R\
**Risk** Live read, timer ownership, reliability\
**Disposition** Use boot logs/software statistics; defer direct reads

Related Owl free-running and clock-event timers serve different jobs. Generic uptime/timekeeping can call a clocksource read, and debug timer paths can invoke providers. This does not show a read effect on every counter.

**Impact and observation** Software snapshot cost is low for standard paths. Counter reprogramming, rollover and provider-specific raw read effects require separate source evidence.

**Follow-up** Specify width, rate, wrap, stopped states and latch/ack semantics. Keep nominal 24 MHz and observed software IRQ rates distinct. [Technical evidence](measurement-safety-research.md#clocks-cpu-and-timing).

### SR-019

**GPIO value and provider attributes** · Substantiated with qualifications · D/H/R/B\
**Risk** MMIO or PMIC bus, ownership\
**Disposition** Names/links only until exact provider review

A GPIO read dispatches chip get. SoC GPIO can read its mapped bank, while ATC2603C SGPIO has a distinct PMIC-backed get implementation. Export, direction and consumer ownership are different operations.

**Impact and observation** Gated providers or PMIC can return error or stale state. A failed read says little about actual pin level or restoration.

**Follow-up** Require already present exact pin, provider, direction and appropriate interpretation. No blanket hardware hazard inferred for a single read. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-020

**Pinctrl diagnostics** · Partially substantiated · D/H/R\
**Risk** Provider callbacks, possible MMIO, lock scope\
**Disposition** Defer debug reads; use offline pinctrl DT

Generic pinmux ownership presentation and per-pin/provider debug prints are different. Some generic views format registered state; provider hooks may read registers. No exact live Owl debug node attribution was established.

**Impact and observation** Impact cannot be assessed across all pinctrl callbacks. Record independent pin/provider state before relying on a comparison.

**Follow-up** Identify one specific pinctrl callback and active device state. Avoid debugfs mounting as a discovery step. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-021

**Input event and joystick devices** · Substantiated with qualifications · D/H/R/B\
**Risk** Open/close activation, blocking, private input\
**Disposition** Use input registration or names; defer event opens

evdev opening allocates a per-client queue and can call input_open_device; the first user can invoke the provider open callback. A blocking read may wait for events and dequeues that client's events. This does not imply stealing another evdev client's queue.

**Impact and observation** Open/close can affect input lifecycle, while process-local event loss may be invisible elsewhere. An idle read can wait indefinitely.

**Follow-up** Record input driver and existing consumers; use registration for binding research without capturing user input. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-022

**Framebuffer node and driver-specific attributes** · Substantiated with qualifications · D/H/R/B/F\
**Risk** Provider open/read effects, buffer/privacy\
**Disposition** Cached geometry candidate; defer node/open/ioctl

fbmem dispatches provider open/release/read or falls back to mapped framebuffer memory. Related Owl open/release maintain software reference bookkeeping. #75 show_virtual and show_bpp load fb_info fields; V3 collected those paths.

**Impact and observation** Ordinary geometry is low impact when attributed. Node lifecycle or reading private buffers has different scope. Geometry is not independent display evidence.

**Follow-up** Use cached geometry; it does not establish live timing, scanout address, page selection or GPU activity. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-023

**Audio/codec nodes and diagnostics** · Partially substantiated · D/H/R\
**Risk** Exclusive resources, PM and codec effects\
**Disposition** Defer ALSA device open/codec reads; use card metadata

ALSA PCM open can wait for a substream or initialize it, then invokes PCM driver callbacks. ASoC and ATC2603C handling may change device state. No exact shipped passive codec-meter path was established.

**Impact and observation** Waiting for a stream and active power/mixer changes depend on driver and state. Device output alone cannot certify release or idle restoration.

**Follow-up** Use names and bindings. Identify stream/provider and idle/power effects before any targeted experiment. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-024

**RTC nodes or RTC-backed attributes** · Substantiated with qualifications · D/H/R/B\
**Risk** Exclusive open, bus, timing snapshot\
**Disposition** System time and names distinct; defer hardware-backed reads

RTC dev open takes a busy flag and may call a driver open callback. RTC_RD_TIME dispatches the provider. #75 ATC260x readtime calls atc260x_reg_read four times; a timestamp does not identify transaction success for all other RTC operations or establish wall-clock truth.

**Impact and observation** Bus cost and RTC exclusivity are possible despite read-only intent. Comparing against host time can reveal drift, format or initialization issues.

**Follow-up** Map rtcN to its provider. Use only reviewed fixed attributes and distinguish system time, RTC time and alarm status. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-025

**Watchdog nodes and attributes** · Substantiated with qualifications · D/H/R/B\
**Risk** Hardware state, reset, driver interference\
**Disposition** No device-node open in passive research

#75 watchdog_open calls watchdog_start; Owl implementation enables/programs hardware. Release behavior depends on stop/magic/nowayout policy and device state. Read-only open can suffice. A reset was not attributed to ADB.

**Impact and observation** Possible reset has high experimental impact, and a started watchdog may persist after an ordinary close. No deliberate open needed to verify the path.

**Follow-up** Use offline registration and exact diagnostic history. Separate any existing static sysfs registration from the node. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-026

**Media accelerator nodes and vendor ioctls** · Unresolved · D/H/R\
**Risk** Unknown lifecycle, buffer ownership and power\
**Disposition** Defer device-node paths

V3 resources identify DE, VDE and VCE windows and registrations. They establish neither node ownership nor passive fops. Broad driver-family analogy cannot establish a specific open or release.

**Impact and observation** Impact, detection and recovery unresolved until exact node fops and buffering are mapped.

**Follow-up** Start from offline binaries/driver registration, then exact fops. No same-family extrapolation. [Technical evidence](measurement-safety-research.md#graphics-input-audio-and-rtc).

### SR-027

**Debugfs, vendor procfs and unreviewed sysfs** · Substantiated with qualifications · D/H/R/B\
**Risk** Arbitrary callbacks, resource cost, evidence consumption\
**Disposition** Defer contents until per-interface attribution

Debugfs open may itself do bus I/O. Sysfs show can invoke hardware or return zero bytes after side effects; trace_pipe can consume or wait. Broad registration enumeration should never substitute for per-file callback review.

**Impact and observation** Effects range from formatting to consuming diagnostic data or blocking. Empty/short output is ambiguous unless the exact implementation is known.

**Follow-up** Use only a separately scoped exact path. Cross-reference specific fan-out and PM accounting discoveries SR-048 and SR-051. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-028

**Storage/MMC diagnostics** · Substantiated with qualifications · D/H/R/F\
**Risk** Card commands, claimed host, filesystem interference\
**Disposition** Cached type and registration candidate; diagnostics deferred

Linux 3.10 MMC device attributes can format saved fields. Opening mmc ext_csd debugfs claims the host and gets a new EXT_CSD; this is an MMC example, not proof that the TF1 SD card exposes it.

**Impact and observation** Cached metadata has low impact. Active requests can delay normal card I/O. Removal during access is outside this scope.

**Follow-up** Use DT, type and ancestry to identify SD2. Review each provider path and separate card type from device number. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-029

**Power key, wake sources, USB role, backlight and power domains** · Substantiated with qualifications · D/H/R/B\
**Risk** PM and hardware/measurement state\
**Disposition** Review exact cached summaries; defer PMIC-backed path

Power input registration, gadget config, and runtime-PM bookkeeping can be software fields. PMIC power-key/status and some backlight/regulator getters can reach hardware. #75 halt has an external-supply branch; cable presence changes experimental context.

**Impact and observation** Software role/cache fields can look stable during physical changes. Rail and wake outcomes require independent witnesses.

**Follow-up** Preserve one stable USB condition per scope and never infer actual rail or wake behavior from class names or role state. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-030

**Direct physical memory and /dev/mem** · Substantiated · P/H/R\
**Risk** Ownership bypass, fault/hang, data exposure\
**Disposition** Outside passive research

The v3.10 char-mem read path maps/copies addressed physical pages, subject to arch policy. A mapping or success does not establish access semantics; peripheral reads still have hardware effects.

**Impact and observation** An invalid or consuming read can fault, hang or lose data. Recovery and detectability depend on the addressed hardware or kernel object.

**Follow-up** Use owned OS summaries or offline source/firmware. Exact addresses and register rules belong to separately reviewed research. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-031

**Raw MMIO and bulk register snapshots** · Substantiated with qualifications · P/H/R\
**Risk** Destructive reads, bus fault, ownership\
**Disposition** Outside passive research

Some registers are consuming, such as FIFO data; accesses to disabled/unmapped blocks are platform-dependent. A W1C label only describes a write effect. No general claim that read-only/status registers clear on read.

**Impact and observation** Consumed FIFO or interrupt state may be irrecoverable. A bounded host wait cannot detect the causal state change.

**Follow-up** Require each register's semantics, clocking and owner; borrow no hardware safety from emulated output. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-032

**Raw I²C and manual register reads** · Substantiated · P/H/R\
**Risk** Driver concurrency and target pointer, transaction effects\
**Disposition** Outside passive research

i2c-dev read is a bus receive. Combined transactions can write a register index before repeated start. Adapter serialization protects transfer ordering, not client/register semantics, inter-command sequences, or kernel driver's concurrent policy.

**Impact and observation** Pointer and target state changes can be silent. They can affect other bus users and are reversible only if exact target semantics are known.

**Follow-up** Use registration/DT and shipped controller/provider disassembly. No raw access to validate cached getters. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-033

**Blind I²C scans and bulk bus dumps** · Substantiated · P/H/R\
**Risk** Unspecified probe effects, boundedness and interference\
**Disposition** Outside passive research

i2cdetect commonly uses SMBus quick-write or receive-byte operations. The tool documents device-dependent side effects. Neither absence nor a busy response establishes a device's electrical state.

**Impact and observation** Effects depend on the addressed client and probe type. A printed scan cannot establish absence of perturbation.

**Follow-up** Map DT and known firmware first. No scan for inventory. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-034

**PMIC register dumps** · Substantiated with qualifications · P/H/R/B\
**Risk** Power policy, status ownership, shared transport\
**Disposition** Outside passive research

#75 PMIC reg_read dispatches normal regmap or a direct backend. Related reg_dbg show prints usage text, while its store interface can issue direct reads or writes; pstore and auxadc are distinct interfaces. No evidence that all PMIC status reads clear or cause a permanent effect.

**Impact and observation** A PMIC transaction may affect power state interpretation or driver ownership. Further reads cannot be presumed harmless for verification.

**Follow-up** Only offline maps and existing controlled records. Attribute masks, caching and read side effects register by register. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-035

**Raw block devices and on-device imaging** · Substantiated with qualifications · P/H/R\
**Risk** Physical storage I/O, resource and private content\
**Disposition** Outside passive research

Block open acquires device resources and can invoke disk/partition handling. Reads schedule storage traffic. Throughput and concurrent filesystem changes can invalidate a live image. This is a different category from partition metadata.

**Impact and observation** High potential for privacy and consistency loss in active images. Short reads/latency may be detectable, but content exposure is not reversible.

**Follow-up** Use spare-card offline evidence under separate owner scope, or MR-009 cached metadata. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-036

**Recursive virtual-file content reads** · Substantiated · P/H/R\
**Risk** Scope expansion, unknown callbacks and load\
**Disposition** Outside passive research

A recursive read invokes descendants' exact callbacks and can cross symlink/mount boundaries. A path listing and lstat on a fixed directory are different interfaces. Name-only discovery remains bounded and enumerated.

**Impact and observation** A successful recursive traversal can hide arbitrary callback effects; individual resource use and recovery cannot be bounded generically.

**Follow-up** Use targeted metadata and no automatic follow into content. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-037

**Log clearing, consuming and following** · Substantiated with qualifications · P/R/B\
**Risk** Evidence loss, waits, privacy\
**Disposition** Bounded non-clearing snapshot candidate; exclude consuming/follow modes

The kernel distinguishes READ_ALL from READ/READ_CLEAR/CLEAR. /proc/kmsg reads the shared unread position; /dev/kmsg readers can have private cursors and are not automatically global clears. trace_pipe is consuming. Plain BusyBox dmesg must still be attributed.

**Impact and observation** Clear/consume can permanently remove evidence. Plain snapshot can still be stale or incomplete after wrap.

**Follow-up** Use one verified snapshot utility and private output. EOF/line count does not guarantee early boot retention. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-038

**Polling, retries, parallel commands and host deadlines** · Substantiated · P/H/F\
**Risk** Cumulative load, ambiguous remote state\
**Disposition** Serialize and stop on uncertainty

Two historical wrapper failures could not verify remote completion. One was recorded at ~63 ms, shorter than the nominal deadline. Host timeout, checked byte cap and remote termination are separate. Useful sampling intervals must be measurement-specific.

**Impact and observation** Cumulative load is avoidable. If a host command times out, actual target completion may remain undetectable.

**Follow-up** Keep one invocation in flight; use a host-side time/output gate with separate remote status evidence where available. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-039

**Arbitrary privileged commands and unreviewed paths** · Corrected · P/D\
**Risk** Authorization and scope\
**Disposition** Exact approved ordinary commands only

The original restriction assumed a fixed executable registry and denied live agent operation. The later PR #13 workflow documents separately approved direct ADB within exact scope. Privilege is a capability and does not qualify a callback.

**Impact and observation** Privilege magnifies the impact of a wrong path. Record reviewed command, consent and observation before drawing hardware conclusions.

**Follow-up** Owner authorization and reviewed command scope replace the retired mechanism; identify already-present UID only. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-040

**Mounts, modules, services, ADB restart, writes/uploads** · Substantiated · P/R\
**Risk** Active state changes, evidence contamination\
**Disposition** Outside passive research

These change filesystem, driver, daemon, privilege or target state. A host ADB client can start a host server if absent, which is a separate host-side change. V3 intentionally wrote a capture directory as a separate procedure.

**Impact and observation** Some changes can persist after the shell exits. Prior artifact restoration concerns require separate evidence and approval.

**Follow-up** Use host-side output and previously supplied artifacts for this profile. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-041

**Hardware settings, register writes and power transitions** · Substantiated · P/R/B\
**Risk** Active state changes\
**Disposition** Outside passive research

CPU/clock/voltage, PMIC, device settings and power commands change the subject of the measurement. Distinguish a read callback containing writes (SR-001/SR-008) from explicitly invoking a setter.

**Impact and observation** Hardware changes can outlive the host connection. Recovery and electrical observation are separate from command exit.

**Follow-up** Use historical independent experiments for interpretation. Scope a future active experiment separately. [Technical evidence](measurement-safety-research.md#shutdown-implications).

### SR-042

**Ordinary files on writable mounts** · Substantiated with qualifications · D/P/R/F\
**Risk** File metadata, evidence integrity\
**Disposition** Use offline copies for sensitive file reads

Reads can call file_accessed/touch_atime under atime policy. noatime/relatime/O_NOATIME and filesystem type affect actual updates. V3 rootfs changes were consistent with startup/service behavior, not proof the script wrote existing file data or unchanged metadata.

**Impact and observation** Atime and service-side effects can go unobserved without metadata controls. Existing rootfs hashes and scope characterize historical evidence.

**Follow-up** No on-target firmware hashing in first session; use known archived hashes and separate board/build witnesses. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-043

**SD CID, serial, CSD, manufacturing date** · Substantiated with qualifications · D/P/R\
**Risk** Privacy and data minimization\
**Disposition** Omit unless separately justified

v3.10 card sysfs often prints stored raw CID/CSD and derived fields. CID/serial may identify media. Date and CSD are not individually proven unique or hardware-dangerous. V3 deliberately omitted them.

**Impact and observation** Identifiers can be exposed irreversibly. Stored-field reads warrant scope review even when no hardware action is shown.

**Follow-up** Use media type, ancestry and partition sizes. Do not publish identifiers unnecessarily. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).

### SR-044

**Raw boot args, logs, DT, MAC, serial, UUID and stderr** · Substantiated with qualifications · D/P/F\
**Risk** Privacy, evidence provenance\
**Disposition** Private raw evidence; minimized projections for sharing

OBS-001 intentionally kept raw capture private. Bootargs, DT and logs can include identifiers, addresses, arguments, paths or application data. Stderr may do the same. These content risks are independent of callback safety.

**Impact and observation** Publication can cause irreversible disclosure. Hash and preserve original private streams separately from parsed or redacted copies.

**Follow-up** Keep bytes and checksums privately; review redaction and explicitly mark unavailable/masked fields. [Technical evidence](measurement-safety-research.md#history-and-comparability).

### SR-045

**Boot UUID** · Corrected · D/P/R/B\
**Risk** Lazy software initialization, privacy\
**Disposition** Omit; no lease dependency

The historical lease exception no longer applies. The legacy UUID handler can lazily materialize boot UUID, contrasted with per-read random UUID behavior. Host session labels and UTS/DT suffice for the proposed discovery.

**Impact and observation** Lazy generation changes software state but is minor. An identifier sent to a shared artifact is harder to recover than a host label.

**Follow-up** Do not collect UUID merely to tie together ordinary ADB invocations. [Technical evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport).

### SR-046

**USB transport and host selector evidence** · Substantiated · D/P/F\
**Risk** Environmental confounding, privacy\
**Disposition** Bounded host discovery and record physical condition

A selected USB transport distinguishes a discovered connection, and no more about charger classification, rail state or remote execution. Host tools can report identifiers; cable connection changes the condition being studied.

**Impact and observation** A disconnect is easy to detect but offers weak power evidence. Underlying power condition must be observed independently.

**Follow-up** Separate host selection, role, VBUS, software online policy, operator-visible off and measured rails. [Technical evidence](measurement-safety-research.md#shutdown-implications).

### SR-047

**Other firmware profiles** · Substantiated · D/P/F\
**Risk** Applicability and comparison integrity\
**Disposition** Offline until separately attributed

Stock, GarlicOS, later Koriki/Batocera, #19, bare metal and 6.12 have separate image/provider provenance. Device family and matching symbols or DT do not imply equivalence.

**Impact and observation** Cross-build mismatch can produce a false conclusion without any visible failure. A new attributable capture can correct it.

**Follow-up** Requalify exact profile/provider, script paths, transport and operating conditions; avoid cross-firmware safety transfer. [Technical evidence](measurement-safety-research.md#firmware-attribution).

### SR-048

**Power-supply uevent aggregate read** · New · R/B\
**Risk** Fan-out, initialization waits, memory allocation\
**Disposition** Exclude from registration-only scope

The device core invokes the power-supply class uevent helper, which loops across advertised properties and calls the same show function. #75 confirms the loop and provider dispatch. One filename can invoke several shared initialization gates. No user-triggered event emission was established by the read.

**Impact and observation** One file can multiply waits and getter invocations. Complete-looking output is not proof that initialization state stayed unchanged.

**Follow-up** Use fixed registration links or provider type once reviewed. Distinct from one named property (SR-003–006). [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-049

**PMIC pstore_dbg persistent fields** · New · R/B\
**Risk** Live bus reads, diagnostic logging, persistence semantics\
**Disposition** Offline first; defer direct read

#75 calls atc260x_pstore_dbg_dump. Related implementation iterates tag descriptors, reads underlying PMIC registers and reports persistent values. It differs from generic Linux pstore files and from raw register or ADC dumps; no persistent write was established for this show path.

**Impact and observation** Tags can be stale and provider access can affect logging or bus load. No tag writes were found in this read path.

**Follow-up** Review tags, cache and privacy before considering an exact view. Preserve separately from power-supply telemetry. [Technical evidence](measurement-safety-research.md#power-supplies-and-pmic).

### SR-050

**CPU PMU perf_event_open and counter sessions** · New · R/B\
**Risk** Hardware programming, IRQ/workload and scheduling effects\
**Disposition** Active measurement, separate scope

#75 includes the perf syscall and ARMv7 event enable path. Related code allocates/installs events, programs PMU event/counter state and may enable overflow IRQs. Reading an existing event differs from creating or enabling one.

**Impact and observation** Active events can change timing and compete for counters. Account for release/cleanup and overflow separately before any experimental benchmark.

**Follow-up** Use CPU topology and software counters first. Benchmarking controls need explicit workload, duration and event attribution. [Technical evidence](measurement-safety-research.md#clocks-cpu-and-timing).

### SR-051

**runtime_active_time and runtime_suspended_time** · New · R/B\
**Risk** Software accounting mutation and locking\
**Disposition** Conditionally suitable if exact device attribution is useful

Both #75 show callbacks call update_pm_runtime_accounting while holding the power lock, then format converted jiffies. This advances accounting without itself asking for device resume. This is a software-state and timebase concern, separate from domain/role/rail queries in SR-029.

**Impact and observation** Timestamp/bookkeeping updates may be silent. No runtime resume requested on the compared path. Reset, disabled PM or signed formatting may affect interpretation.

**Follow-up** Prefer runtime_status when only the software state label is needed. Examine width, reset and PM enable status before comparative sampling. [Technical evidence](measurement-safety-research.md#ownership-buses-and-storage).
