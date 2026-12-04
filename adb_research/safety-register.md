# ADB measurement safety register

Scope is the original ATM7039S RG35XX running standard Koriki v1.0 Linux 3.10.37 #75. The exclusions retain the Part 1 research at `9cb05a3985bdf0c196a02ee791f97b4f917a10b0`. The [measurement registry](measurements.md) distinguishes documented physical results, source support and candidates. An owner-approved plan is required for any live work.

## Principles and evidence grades

A successful read, root permission, a sysfs filename, or a read-only file mode does not establish passivity: open/read/show callbacks can access hardware, acquire locks, clear status, consume data or change software state. A host timeout does not establish termination of a remote operation. Preserve the distinction between possible side effects and demonstrated damage.

* **R (related-source demonstrated):** a concrete side effect or wait is documented in related vendor source; equivalence to the shipped binary is not established.
* **D (documented deferral):** an exclusion or offline-only boundary explicitly recorded in project policy or prior survey; underlying side effects may be unknown.
* **H (hazard hypothesis):** conservative inferred risk, not a device-specific finding.
* **P (policy/privacy):** excluded for scope, evidence integrity, authorization or data minimization, not necessarily hardware danger.

Grades describe evidence, not severity. Multiple grades may apply. No entry here establishes a physically observed ADB-induced hardware failure. Exact release/provider identity, trigger conditions, and safe sampling limits are unresolved unless stated otherwise.

Disposition: **deferred** means no live measurement pending individual review and approval; **prohibited** means outside passive ADB research, potentially requiring a separate research procedure; **restricted data** means minimize or omit from public artifacts. Only operations named in the approved measurement plan may be attempted. Wildcards describe interface families.

## 1. Source-backed side effects and priority exclusions

| ID | Interface / measurement | Evidence and potential effect | Disposition and qualification requirement |
| --- | --- | --- | --- |
| SR-001 | Thermal zone temperature (candidate path `/sys/class/thermal/thermal_zone*/temp`) | R/D: related Owl callback calls sensor reader; reader sets ADC mode, enables alarm IRQ and sensor, waits for readiness without an explicit deadline, disables sensor, clears pending status, and repeats five times under a mutex. | Deferred. Attribute each actual zone/provider to shipped binary; establish status/IRQ ownership, locking, timeout and effects of concurrent thermal management; consider offline evidence first. |
| SR-002 | Battery gauge diagnostic test attribute (candidate name `test_kfifo`) | D: [Historical Part 1 README](https://github.com/CigThePig/ATM7039S/blob/9cb05a3985bdf0c196a02ee791f97b4f917a10b0/adb_research/README.md#measurement-admission) records shared FIFO mutation on a battery gauge test read. Exact attribute spelling, callback and pinned source location have not been independently re-established in this register. | Deferred; do not execute diagnostic tests. Locate exact provider and source; establish shared FIFO ownership and effects on normal gauge operation. |
| SR-003 | Battery `voltage_now`, `current_now`, `capacity`, `temp`, `present`, `online`, `health`, `technology` and other properties | R/D: related `atc260x_bat_get_props` waits for completion during first-power-on and increments shared completion count under mutex, potentially changing first-power-on flag. Voltage/current/capacity/temp cases return stored fields; no direct ADC conversion is shown in these cases. Capacity has an invalid sentinel (-99). | Deferred. Prove exact release attribution, initialization state and synchronization semantics; check cached data age, sentinel and units before considering a narrowly scoped measurement. |
| SR-004 | Battery `status`, `charge_type` | R/D: same initialization wait and state changes as SR-003; delegates to additional check functions. | Deferred. Trace both full callback chains, including any bus transactions and lock ordering. |
| SR-005 | `/sys/class/power_supply/atc260x-usb/*` (including online and voltage) | R/D: related USB getter shares first-power-on completion wait/count; online depends on charger and adapter policy; voltage may return zero for OTG or stored VBUS mV. | Deferred. Establish shipped getter, USB role and charging policy; distinguish cable/host transport from physical power and validate units. |
| SR-006 | `/sys/class/power_supply/atc260x-wall/*` (including online and voltage) | R/D: related wall getter shares first-power-on completion wait/count; online includes adapter classification; voltage returns stored wall mV. | Deferred. Same gate as SR-005; distinguish external supply classes without changing them. |
| SR-007 | PMIC/ADC telemetry and live register-backed power attributes | D/H: potential ADC conversions, I2C transactions, interference with power-management driver or status registers; not every getter performs these operations. | Deferred for provider-mediated telemetry; raw register/bus access prohibited for passive ADB (SR-030–034). Resolve exact callback, ADC ownership, read effects, concurrency and timeout. |
| SR-008 | CPU actual frequency `cpu0/cpufreq/cpuinfo_cur_freq` | D: explicitly excluded driver-backed rate getter; no confirmed harmful outcome. Configured min/max/governor are different measurements. | Deferred. Trace cpufreq and clock provider callback to exact release; determine register access, locking and boundedness. |

Pinned related-source references: [Owl temperature callback](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/thermal/owl_thermal.c#L309-L324), [Owl conversion implementation](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/thermal/owl_thermal.c#L455-L534), [battery property getter](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/power/atc260x_power/atc260x_power_main.c#L1611-L1685), [wall getter](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/power/atc260x_power/atc260x_power_main.c#L367-L410), [USB getter](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/power/atc260x_power/atc260x_power_main.c#L488-L534). The related battery voltage/current getters convert to micro-units; wall/USB voltage getters do not. Do not apply generic sysfs units to the shipped firmware without verification.

## 2. Deferred subsystem reads

| ID | Interface / measurement | Evidence and reason | Required offline work before admission |
| --- | --- | --- | --- |
| SR-009 | Other thermal zone and cooling-device attributes | D/H: provider callbacks unreviewed; registration is not telemetry. | Identify each provider and show callback; examine governor/state effects. |
| SR-010 | `/sys/class/hwmon/*` contents | D/H: possible sensor transactions or conversions. | Attribute providers and review exact per-attribute callbacks. |
| SR-011 | CPU clock rates beyond SR-008; clock framework diagnostics | D/H: clock-provider register reads and locking uncertain. | Resolve clock tree/provider, register semantics and gating state. |
| SR-012 | GPU clocks and PowerVR diagnostic interfaces | D/H: driver-specific behavior and clock-provider access unknown; existing DDK version evidence remains offline. | Attribute exact GPU driver and clock/debug callbacks. |
| SR-013 | GPU device nodes | D/H: opening may initialize or activate hardware. | Trace first-open, read, release, runtime PM and buffer ownership; separate approval if active. |
| SR-014 | Regulator state / diagnostics | D/H: regulator getters may reach PMIC via bus; dependency effects unknown. | Map providers, register/cache semantics and lock ordering. |
| SR-015 | I2C adapter/device-specific attributes | D/H: names are admitted only for registration; callbacks may initiate transactions. | Identify controller and adapter, review each requested callback. |
| SR-016 | DMA controller state | D/H: possible live register reads or status consumption; no live DMA access. | Attribute provider; determine channel ownership and register side effects. |
| SR-017 | `/proc/interrupts` and IRQ diagnostics | D: live formatter/hooks not qualified for direct ADB, despite earlier V3 access. | Review release formatter and any controller hooks; compare existing V3 artifacts offline. |
| SR-018 | Hardware timer/counter diagnostics | D/H: live access semantics unreviewed. | Trace provider and timer ownership; establish non-destructive reads. |
| SR-019 | GPIO values and provider-specific attributes | D/H: reading may reach hardware, behavior depends on provider. | Resolve GPIO controller, pin ownership and callback; no export or direction changes. |
| SR-020 | Pinctrl diagnostics | D/H: possible register access. | Attribute pinctrl implementation and show callbacks; no mux changes. |
| SR-021 | `/dev/input/event*`, joystick/event devices | D/H: open may activate input driver; reads may block or expose user input. | Review first-open/close, polling and queue behavior; prefer registration metadata. |
| SR-022 | `/dev/fb*`, scanout reads and driver-specific framebuffer attributes | D/H: open/read/IOCTL and buffer ownership not reviewed. | Attribute framebuffer driver, first-open and memory ownership; keep cached geometry distinct. |
| SR-023 | Audio/codec device nodes or telemetry | D/H: opening may activate hardware or runtime PM. | Resolve sound/codec providers and open/close behavior. |
| SR-024 | RTC device nodes or hardware-backed time attributes | D/H: possible bus transactions or status effects. | Attribute RTC provider and distinguish stored system time from hardware clock. |
| SR-025 | Watchdog device nodes / driver-specific attributes | D/H: opening a watchdog can activate it; exact implementation unknown. | Review open, close, nowayout and read semantics offline; no live opens in S0. |
| SR-026 | Media accelerators and other vendor device nodes | D/H: unknown driver initialization and hardware callbacks. | Identify exact driver, lifecycle and buffer/PM effects. |
| SR-027 | Debugfs contents, vendor-specific procfs attributes, unreviewed sysfs attributes | D/H: arbitrary show/open callbacks, unbounded waits, possible state changes. | Review one exact path and callback at a time; no debugfs mounting or recursive read. |
| SR-028 | Other storage/MMC attributes, controller state and device-specific diagnostics | D/H: potential card/controller operations; prior V3 metadata scope is not current admission. | Distinguish cached metadata from commands; trace host/card callbacks and storage ownership. |
| SR-029 | Power button, wake sources, USB role, backlight and suspend/power-domain state | D/H: provider-backed reads may access hardware; role/power transitions are not measurements. | Trace PM, GPIO, USB and display providers; compare existing logs and shutdown evidence first. |

Source: [coverage roadmap](coverage.md), [measurement registry](measurements.md), [V3 script](../device/capture.sh). Hypotheses in this table are conservative extensions of the documented boundaries, not claims of confirmed side effects on this unit. The earlier V3 capture admitted additional software paths, but prior success is not automatic authorization for this different transport and profile.

## 3. Prohibited methods for passive ADB

These are method-level prohibitions, independent of the requested measurement. They are not a live test checklist.

| ID | Method | Reason and disposition |
| --- | --- | --- |
| SR-030 | Direct physical memory access via `/dev/mem`, devmem or equivalent | P/H: bypasses drivers and ownership; register/memory semantics unknown. Separate explicitly reviewed research only. |
| SR-031 | Raw MMIO or register dumps, including supposedly read-only registers | P/H: possible read-to-clear, latch, FIFO consumption or access to unclocked blocks. Require register-level evidence and separate experiment. |
| SR-032 | Raw I2C device nodes and manual register reads | P/H: bus operations may change target pointers, consume status or conflict with existing drivers. Require separate bus/provider ownership review. |
| SR-033 | Blind I2C scan or bulk dump | P/H: probe transactions can have device-specific effects. Not appropriate for passive capture. |
| SR-034 | Direct PMIC register dumps | P/H: power-management state, status semantics and concurrent bus ownership unresolved. PR #12 controlled diagnostics are separate. |
| SR-035 | Raw block devices, SD card images read on-device, unrestricted device node access | P/H: unqualified I/O, resource and privacy effects. Use separately approved host-side offline card imaging or existing artifacts. |
| SR-036 | Recursive content reads of sysfs, procfs or debugfs | P/H: invokes unknown callbacks and defeats per-probe bounds. Names/existence only for exact paths in an approved plan. |
| SR-037 | Log clearing or consuming/following interfaces, including `dmesg -c` | P: changes or consumes diagnostic evidence, or produces unbounded collection. Use approved bounded non-clearing ring snapshot only. |
| SR-038 | Polling, repeated retries, parallel device commands, unbounded reads | P/H: cumulative effects and unknown remote completion. Use plan bounds and stop on an uncertain operation. |
| SR-039 | Interactive root shell, arbitrary paths or unreviewed commands | P: bypasses exact plan scope, target and budget. A local agent may issue only the exact commands approved for that session. |
| SR-040 | Mounting/remounting filesystems or debugfs; module loading; daemon/service changes; ADB root/restart; uploads or target output files | P: changes target state or trust boundary. Not part of passive profile. |
| SR-041 | Clock, voltage, regulator, backlight, GPIO, pinmux, USB role or CPU settings; register writes; reboot, suspend and shutdown | P: active state-changing operations; require separate explicit procedures, outside this register's admission path. |

## 4. Data minimization and observational limits

| ID | Data / access | Evidence and disposition |
| --- | --- | --- |
| SR-042 | Ordinary files on writable mounts | D/P: reads may update access metadata (relatime); excluded from passive target file collection. Running existing shell/utilities may still affect bookkeeping; do not claim byte-for-byte immutability. |
| SR-043 | SD CID, serial, CSD, manufacturing date | D/P: earlier V3 allowlist excludes these; unique identifying fields and unnecessary data. CSD/date exclusion is not evidence of a hardware hazard. |
| SR-044 | Raw boot arguments, raw logs, full device-tree dumps, MAC addresses, serials, UUIDs, USB paths and raw stderr | D/P: may contain private identifiers or unreviewed content. Only reviewed, minimized fields are public. Raw logs and existing V3 archives stay private unless separately reviewed. |
| SR-045 | Kernel boot UUID | D/P: Part 1 used this value as a lease exception; reading it can generate it if not materialized. Excluded from direct research and from evidence publication. |
| SR-046 | USB connection and host selection metadata | D/P: permitted bounded host evidence does not establish rail power, charging status or physical shutdown. Keep these observations independent. |
| SR-047 | Other firmware profiles (GarlicOS, stock Anbernic, bare metal, Linux 6.12, OpenOyster) | D/P: offline only; no assumption that matching hardware implies matching kernel callbacks or safe paths. Require independent profile review. |

## 5. Current admission and shutdown relevance

At the reviewed baseline the design catalogue had 35 proposed measurement IDs; the executable registry implements 11 fixed device probes (including two identity items) and one host-only item. The other 23 are not admitted. This register is a separate, new SR-numbered inventory of interface families and methods, not a reconstruction of the original 35 IDs. The original full catalogue has not been recovered verbatim. The [measurement registry](measurements.md) preserves the reviewed scope as documented research. The [first session](physical-validation.md) gates the approved baseline on identity and stops on uncertainty. Broader scope or another firmware requires its own review and approval.

For PR #12 prioritize offline attribution of USB/wall/battery getter semantics (SR-003–007), I2C controller completion and PMIC access (SR-015, SR-031–034), regulator and clock dependencies (SR-011, SR-014), and wake/power policy (SR-029). [Shutdown dossier](shutdown-report.md) describes unchanged SYS_CTL3 readbacks in OBS-005/007 and unresolved controller/electrical alternatives. Existing registration/log evidence does not prove a transaction reached the PMIC; ADB disconnection does not prove rail removal. Do not use a connected ADB session to substitute for the independently approved USB-disconnected PR #12 test or modify shutdown logic here.

## 6. Admission and maintenance workflow

For each proposed measurement:

1. Record stable SR ID, research question, exact path/operation, target release/build and provider. Pin source URL/commit and callback line range; independently attribute the running binary or document the gap.
2. Trace open/read/show/release and nested helpers, locks, waits, timeout bounds, register semantics (including clear-on-read), bus/ADC effects, power/clock dependencies, data freshness, units, sentinel values and privacy. Explicitly distinguish cached data from hardware transactions.
3. Determine whether existing offline firmware, logs, V3/QR captures or source analysis can answer the question without new device access. Record uncertainty and alternative hypotheses. Rank evidence separately from potential severity.
4. Propose the narrowest single measurement with a reviewed fixed command, expected output, byte/time limits, explicit target, completion evidence and stop criteria. Hardware-backed or state-changing work needs a separately reviewed scope; never promote it to S0 simply because it uses a read syscall.
5. Obtain code review and separate owner authorization for exact artifacts and physical scope. Define controls, stop/recovery criteria and independent evidence of actual device behavior. Do not automatically retry or assume host cancellation stopped the device.
6. Record result, provenance, conditions and limitations; an individual successful read does not establish universal safety, repeated-sampling safety or safety on other firmware. Update the register and coverage roadmap; Admission requires a reviewed change to the measurement specification and a separately authorized physical plan.

Keep historical SR IDs stable and append new entries. Maintain evidence grade and disposition independently, record attribution improvements or contradictory results, and never silently weaken an exclusion. Documentation may describe prohibited operations but must not provide automatic execution paths or grant authority.

## Project references

* [PR #13](https://github.com/CigThePig/ATM7039S/pull/13), [README](README.md), [measurement registry](measurements.md), [coverage](coverage.md), [physical validation](physical-validation.md), [shutdown dossier](shutdown-report.md).
* [V3 first hardware capture](../reports/v3-first-hardware-capture.md), [V3 procedure](../device/README.md), [V3 capture allowlist](../device/capture.sh), [spare-card risk assessment](../reports/spare-card-risk.md).
* [Related vendor I2C/PMIC driver](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/drivers/mfd/atc260x-i2c.c), [vendor halt policy](https://github.com/rg35xx-cfw/s500_kernel/blob/81cc77b59250341b9abe90ed4188cde7b7aa1eeb/arch/arm/mach-owl/pm-owl.c#L156-L186). Related-source behavior is not automatically shipped behavior.
