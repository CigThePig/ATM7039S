# ADB measurement register

Standard Koriki v1.0 on the original ATM7039S RG35XX, Linux 3.10.37 #75. These are research scopes. Each exact invocation needs owner-authorized qualification before treating it as established for direct ADB. Generic tools and kernel state produce overhead even when hardware is not sampled. Evidence and interpretation for the relevant callbacks are in [the technical report](measurement-safety-research.md).

## Qualification terms and scope

| Term | Meaning |
| --- | --- |
| Physically exercised | Historical evidence shows delivery of the identified result through V3 or through reported direct ADB, as stated for each entry. Side-effect controls and exact new ADB invocation may be outstanding. |
| Physically qualified | Controlled execution and outcome support a narrowly stated build, use and operating condition. No new entry has this status. |
| Source-supported candidate | Reviewed source/implementation supports suitability for a narrowly described operation. Path availability and physical scope remain pending. |
| Conditionally suitable | An explicit provider, initialization or measurement condition must be met. |
| Unresolved | There is insufficient evidence about availability, data, provider or observation effects. |
| Unsuitable for passive research | Evidence indicates active operation or such material uncertainty that exact separate control is required. |

A status describes the stated method and subgroup only. A measured value and an independently confirmed lack of perturbation require their own evidence. The default later attempt is **one** read per exact field, via a single trusted host ADB client with 5 s per command and 8 KiB combined host output. The rows that need larger limits specify them. The [plan](measurement-qualification-plan.md) gives controls, missing-data treatment and stop conditions. Generic baselines are performed on the owner-identified standard spare card, idle desktop, unchanged power/cable state and already-root shell according to the documented PR #13 profile. UID is recorded without elevating. Firmware identity is build-consistent unless backed by offline artifact evidence.

**Notation.** A file is read once using the verified existing shell utility. Listed files and commands are individual operations. `ROOTFREQ` means `/sys/devices/system/cpu/cpu0/cpufreq`. Instance placeholders (e.g., `{slot}`) must be resolved offline or by separately approved fixed name metadata, and then frozen in the approval record. A candidate is never authorization to recursively expand a glob, discover by reading sibling files, or follow a dynamic link into content.

## Identity and legacy baseline

### MR-001

**Host discovery and USB transport** · **Physically exercised** as ordinary ADB discovery, with the exact prior host version/selector options unavailable.

Individually run host-side `adb.exe version` and `adb.exe devices -l`. Confirm one owner-identified USB device and remember the exact private selector. Output is host executable/version and device state/transport metadata; names may be absent. ADB may start a host service if needed, and enumerating devices may observe existing handshakes; the result describes connectivity, never charger source, USB role proof, remote exit, or rails. Record approved host tool, power conditions and time. Verify selector before the shell stage and after completed work if connection remains stable. [SR-038](safety-register.md#sr-038) · [SR-046](safety-register.md#sr-046) · [transport evidence](measurement-safety-research.md#diagnostic-plumbing-and-transport)

### MR-002

**Kernel build, architecture and current credentials** · **Physically exercised** as reported direct shell and exact version data through V3. Four independent direct commands `uname -r`, `uname -v`, `uname -m`, `id -u`; optional bounded `cat /proc/version` only when separately approved to get compiler/build banner.

UTS and current task credentials are software metadata. Expect 3.10.37 / #75 SMP PREEMPT July 17 2023 / armv7l / effective UID 0 for the current profile. A mismatching banner or unexpected identity ends this profile. Successful output can match without cryptographically identifying loaded bytes. Establish known boot-file hashes from offline evidence when release exactness matters. [SR-039](safety-register.md#sr-039) · [SR-045](safety-register.md#sr-045) · [firmware attribution](measurement-safety-research.md#firmware-attribution)

### MR-003

**Bounded OF identity and boot configuration** · **Physically exercised** through the V3 OF export. Use `od -An -v -tx1 /proc/device-tree/model` and separately `od -An -v -tx1 /proc/device-tree/compatible`. Decode complete NUL-terminated strings offline. Expect V6C label and `actions,gs705a` then `actions,atm7059a`. VFS formats/copies kernel device-tree data, which may include bootloader changes. Confirm actual handheld model by independent owner evidence. If justified for SD2/console scope, add separately approved `cat /proc/cmdline` and retain raw bytes privately. Report only comparable fields such as boot_dev and console. [SR-036](safety-register.md#sr-036) · [SR-044](safety-register.md#sr-044) · [firmware attribution](measurement-safety-research.md#firmware-attribution)

### MR-004

**CPU architecture/topology and online state** · **Physically exercised** in V3. Read `/proc/cpuinfo` (32 KiB) and one-shot masks `/sys/devices/system/cpu/possible`, `present`, `online`. ARM CPU identification and SMP masks are kernel summaries. Expected V3 comparators are Cortex-A9 part 0xc09 and CPU 0–3. Optional fixed OF CPU paths are a separate, static representation. Hotplug can change mask mid-session. Architecture labels alone do not establish board wiring. MR-004 can identify differences worth reconciling before adding SMP to modern Linux. [SR-047](safety-register.md#sr-047) · [CPU and timing](measurement-safety-research.md#clocks-cpu-and-timing)

### MR-005

**Configured cpufreq policy** · **Physically exercised** through V3 and AB04. Read each exact `ROOTFREQ/scaling_min_freq`, `scaling_max_freq` and `scaling_governor`; `scaling_cur_freq` is an optional separate field. Related source and the inspected #75 policy code formats stored fields with synchronization, and armv7 actual-clock getter is excluded. Policy range/cur fields in kHz, governor string. AB04 saw 240,000–1,008,000 kHz and the performance governor. CPU-02 leaves the optional current-policy field outside its three-field Stage B scope. Profile stage and load may change them across early boot or applications. Report declared policy and compare offline; do not infer actual PLL waveform, validated OPPs or hardware safety from the response. [SR-008](safety-register.md#sr-008) · [SR-011](safety-register.md#sr-011) · [clock getter review](measurement-safety-research.md#clocks-cpu-and-timing)

### MR-006

**Linux memory accounting** · **Physically exercised** in V3. One read of `/proc/meminfo`, standard kernel counters, with output projected to MemTotal/MemAvailable where present, MemFree, and CMA fields where available. OBS-001 MemTotal 237548 KiB. Values are snapshots of allocatable and in-use memory, with fields sampled under different accounting scopes. Older kernel may lack MemAvailable. Use selected fields for reservation and RAM-budget comparisons against modern Linux, with no double-subtraction or inference of trained DRAM. [SR-044](safety-register.md#sr-044) · [historical memory baseline](measurement-safety-research.md#history-and-comparability)

### MR-007

**Declared/reserved memory and Linux resource regions** · **Physically exercised** through V3. Separately `cat /proc/iomem` (32 KiB), `od -An -v -tx1 /proc/device-tree/#address-cells`, `/proc/device-tree/#size-cells`, and `/proc/device-tree/memory/reg`. The last two use the same exact od options in separate calls. For a reservation, first identify a single exact reviewed `reg` field offline; no traversal. Data are Linux resource-tree and OF bytes with big-endian cells. Expected memory size is 256 MiB in legacy while P12 reserves specific ranges and runtime views may redact addresses. Preserve private data where appropriate. Missing/zero-masked regions and allocated/firmware-owned regions have distinct meanings. [SR-030](safety-register.md#sr-030) · [SR-044](safety-register.md#sr-044) · [historical memory baseline](measurement-safety-research.md#history-and-comparability)

### MR-008

**Loaded modules** · **Physically exercised** through V3 `/proc/modules`. One read, <=32 KiB. Kernel formats a maintained runtime list and references under module synchronization. Expect modules including gauge, PVR and DRM on comparable build, with init-time variance and no guarantee a module bound or used the hardware. Preserve raw addresses privately and project name/state only. Compare against offline ELF vermagic and aliases before attributing providers such as SR-002. [SR-002](safety-register.md#sr-002) · [SR-012](safety-register.md#sr-012) · [SR-044](safety-register.md#sr-044) · [runtime history](measurement-safety-research.md#history-and-comparability)

### MR-009

**Storage registration and TF1/SD2** · **Physically exercised** through V3 probes. Separately `cat /proc/partitions`, `cat /proc/mounts`, `readlink /sys/block/mmcblk0`, and `cat /sys/block/mmcblk0/device/type`. <=32 KiB each. AB04 linked `/boot` on `mmcblk0p1` to type `SD` and controller `0xb0238000` through the vendor `emmc_boot_card` child. The child label and Linux number alone do not identify SD2. These reads reflect registered sizes/resources and current mounts. Linux MMC removable=0 can describe an SD card. Mount options and sizes may change; keep raw mounts private, and omit CID/serial and raw data. [SR-028](safety-register.md#sr-028) · [SR-035](safety-register.md#sr-035) · [SR-043](safety-register.md#sr-043) · [storage review](measurement-safety-research.md#ownership-buses-and-storage)

### MR-010

**Framebuffer registration and geometry** · **Physically exercised** through V3. Read `/proc/fb` and separately `/sys/class/graphics/fb0/virtual_size`, `bits_per_pixel` and optionally `stride` after binding. The latter fields are in the same fixed fb0 directory. B75 geometry callbacks use cached structure fields. Expect owlfb registrations, fb0 640×960 virtual, 32 bpp, stride 2560 on comparable Koriki. Modes and stride are not physical panel signals. Compare modern simplefb with independent provider and boot geometry. No device-node access. [SR-022](safety-register.md#sr-022) · [framebuffer review](measurement-safety-research.md#graphics-input-audio-and-rtc)

### MR-011

**Non-clearing kernel ring snapshot** · **Physically exercised** in V3. One `/bin/dmesg` with zero arguments after offline attribution to the released BusyBox applet, 10 s and 256 KiB. Expected time-stamped retained ring lines, commonly including boot identity, MMC/GPU and CPU bring-up. Read size and snapshot via syslog; the read shell itself can affect ordinary activity. Ring truncation, cap, wrap and merged error output must be recorded. Private retaining/linkage only, with selected binding lines and no raw dumps in shared results. Useful for early clock, IRQ, regulator and PMIC attribution if relevant messages survive. [SR-037](safety-register.md#sr-037) · [SR-044](safety-register.md#sr-044) · [log path](measurement-safety-research.md#diagnostic-plumbing-and-transport)

### MR-012

**Legacy IRQ snapshot** · **Conditionally suitable**; V3 successfully read a single `/proc/interrupts` item. One read with <=32 KiB once the active chip hooks and workflow scope are reviewed. B75 per-CPU software counters and provider-print hook. Capture CPU columns and selected action/hwirq labels privately. Expect parseable IRQ and IPI rows; selected historical OBS-001 actions are in the [qualification findings](measurement-qualification-findings.md#c1-current-clocksource-and-irq-reporting). Live collection is deferred because print-hook coverage is incomplete. A one-shot snapshot does not establish rate, pending or ACK state. Any second snapshot requires an explicit independent sampling design and exact interval, boot/CPU state and counts. [SR-017](safety-register.md#sr-017) · [IRQ analysis](measurement-safety-research.md#clocks-cpu-and-timing)

### MR-013

**Clocksource selection labels and time base** · **Source-supported candidate** for `/sys/devices/system/clocksource/clocksource0/current_clocksource` and separately `available_clocksource` at the same fixed directory. The exact #75 current-label getter reads the name under a mutex. The owner deferred a fresh label sample on utility grounds. [C1 evidence](measurement-qualification-findings.md#c1-current-clocksource-and-irq-reporting). Expected a current label, with available list reflecting registered candidates. Compare boot logs and PR #12 timer compatibility. Names cannot derive actual oscillator rate. V3 separately exercised `/proc/uptime`, which can read a normal underlying clocksource and reports summed idle time. Optional one-shot uptime is a distinct, low-effect timekeeping observation. [SR-011](safety-register.md#sr-011) · [SR-018](safety-register.md#sr-018) · [timer review](measurement-safety-research.md#clocks-cpu-and-timing)

## Registration and narrow additions

### MR-014

**Driver and device names** · **Source-supported candidate.** Start with one reviewed directory, using a bounded shallow names-only listing or fixed symlink read. Candidate scopes include `/sys/bus/i2c/devices`, `/sys/class/mmc_host`, `/sys/class/graphics`, `/sys/class/input`, `/sys/class/power_supply`, `/sys/class/thermal`, `/sys/class/hwmon`, `/sys/class/sound` and `/sys/class/udc`. Select needed directories in the approval, 32 KiB ceiling each. Names/kobjects/links reflect registration at collection. Do not expand subsystems recursively, read dynamic content, or use `uevent` as metadata. Names can omit provider activity and are not evidence of a powered/working device. USB and I²C identifiers may be private. [SR-009](safety-register.md#sr-009) · [SR-015](safety-register.md#sr-015) · [SR-036](safety-register.md#sr-036) · [SR-048](safety-register.md#sr-048) · [registration analysis](measurement-safety-research.md#ownership-buses-and-storage)

### MR-015

**Static power-supply class label** · **Source-supported candidate.** Exact `/sys/class/power_supply/{verified name}/type` read, one of `battery`, `atc260x-usb`, `atc260x-wall` per scope after registration. B75 generic `type` shortcut formats the stored power supply category without a provider getter. E.g. Battery, USB or Mains labels. They describe registration; category does not reflect actual wall or USB classification, voltage or rail. Connect direct evidence to the shipped class callback and verify the exact path before attempting. [SR-003](safety-register.md#sr-003) · [SR-005](safety-register.md#sr-005) · [SR-006](safety-register.md#sr-006) · [SR-048](safety-register.md#sr-048) · [power-supply analysis](measurement-safety-research.md#power-supplies-and-pmic)

### MR-016

**USB gadget software state** · **Unresolved** exact provider; related Android gadget path is `/sys/class/android_usb/android0/state`, generic UDC candidate is `/sys/class/udc/{fixed-device}/state`. Use one exact path only if verified offline/runtime registration. Related and inspected #75 built-in Android show formats connected/configured state under a spinlock. The shipped image also has a gadget module, so do not transfer the singleton path or binding from that static evidence. Device role, host ADB path, power class and VBUS presence remain separate. Useful only for transport reproduction and context; no role programming or descriptors carrying unique serials. [SR-029](safety-register.md#sr-029) · [SR-040](safety-register.md#sr-040) · [SR-046](safety-register.md#sr-046) · [gadget analysis](measurement-safety-research.md#ownership-buses-and-storage)

### MR-017

**PMIC/adapter binding by fixed symlink/OF data** · **Source-supported candidate.** After MR-014's names are reviewed, separately `readlink /sys/bus/i2c/devices/{verified 0x65-client}/driver` and narrowly defined `readlink /sys/bus/i2c/devices/{verified adapter}/device`, if they exist. Resolve DT alias and controller resource offline first. This is a symlink path/result, no dereference into driver file contents or PMIC transactions. Expect an Owl I²C adapter and ATC260x client ancestry for the release case. Exact Linux index and symlink presence can differ. The [original OBS-001 evidence](physical-validation-record.md#historical-b3-closeout) already closes B3 for the normal PR #12 legacy comparator. No new symlink cohort is needed for that question. It cannot record progress or physical transaction completion. [SR-015](safety-register.md#sr-015) · [SR-032](safety-register.md#sr-032) · [shutdown implications](measurement-safety-research.md#shutdown-implications)

### MR-018

**Selected cached charger fields** · **Conditionally suitable**, with prerequisite currently open. One exact named property, e.g. `/sys/class/power_supply/battery/voltage_now`, or one provider's `online` only after externally substantiating that the early gate is cleared, mapping binding, and recording power conditions. No substitute read to force initialization, aggregate `uevent`, repeated sampling or hardware ADC. Expected a signed/unsigned scalar depending on field. Battery voltage/current µ-units, temp tenths, capacity -99 sentinel; USB/wall volts are mV in inspected implementation and 0 can be role-derived. One value records software output, not its update time or contemporaneous physical state. Evidence and uncertainty warrant deferring live qualification until the condition can be met. [SR-003](safety-register.md#sr-003) · [SR-004](safety-register.md#sr-004) · [SR-005](safety-register.md#sr-005) · [SR-006](safety-register.md#sr-006) · [SR-048](safety-register.md#sr-048) · [power analysis](measurement-safety-research.md#power-supplies-and-pmic)

### MR-019

**Runtime PM label and time accounting** · **Conditionally suitable.** One exact standard `{verified device}/power/runtime_status` under resolved sysfs path; expected active, suspended, resuming, suspending, error or unsupported if exposed, subject to the build. The exact #75 enum getter uses framework fields without provider calls or accounting updates. Runtime-active and suspended duration getters update accounting under the power lock. C3 stays deferred until an exact live provider/path and a necessary question are established. [C3 evidence](measurement-qualification-findings.md#c3-software-runtime-status-and-usb-state). Device power manager enum and cumulative duration reflect software policy, not a rail. Signed formatting, disabled state and wrap/boot affect comparisons. Approve exact attribute and avoid this category when registration already answers the question. [SR-029](safety-register.md#sr-029) · [SR-051](safety-register.md#sr-051) · [runtime PM detail](measurement-safety-research.md#ownership-buses-and-storage)

### MR-020

**Kernel configuration and known absence** · **Unresolved** as a live source on Koriki #75. Use archived build metadata and recovered feature evidence. A one-shot fixed metadata existence check for `/proc/config.gz` can document a future firmware capability if justified, without opening it. Missing in OBS-001 and no IKCONFIG marker recovered. A readable compressed config on another release needs separate scope and output sizing. Compiled options and shipped module presence do not show runtime binding. [SR-044](safety-register.md#sr-044) · [SR-047](safety-register.md#sr-047) · [firmware attribution](measurement-safety-research.md#firmware-attribution)

### MR-021

**PVR driver-version report** · **Physically exercised** in V3 at `/proc/pvr/version`, 110 bytes and matching module DDK metadata. Use the existing sanitized result and ELF first. A later exact direct read of that path requires tracing shipped proc fops and initialization/wait independently; V3 success does not settle them. Expected DDK build 3625561 and the reported system revision if still loaded. A version string does not measure clock, power or hardware stepping independently. [SR-012](safety-register.md#sr-012) · [SR-013](safety-register.md#sr-013) · [GPU analysis](measurement-safety-research.md#graphics-input-audio-and-rtc)

### MR-022

**Provider-specific temperature, raw power telemetry and performance counters** · **Unsuitable for passive research.** This boundary records the desired physical information and appropriate evidence route. Owl TMU zone temps can run active conversions under mutex with unbounded ready wait, PMIC diagnostic getters may initiate multiple accesses, and hardware perf sessions program counters. Use related source, released binary evidence, existing optical data or a specifically controlled future procedure. None is part of Stages A–C. A raw physical process would need named provider/channel and independent bounds, units and perturbation controls. [SR-001](safety-register.md#sr-001) · [SR-007](safety-register.md#sr-007) · [SR-010](safety-register.md#sr-010) · [SR-050](safety-register.md#sr-050)
