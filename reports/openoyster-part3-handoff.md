# OpenOyster PR #16: handoff to Part 3

Part 2 (SMP, USB, RTC and diagnostics) is offline work only. Nothing in it has run on the handheld. Every physical statement below is from OBS-013–015 (PR #15 packages).

## State of each subsystem

| Subsystem | Cause / change | Offline evidence | Physical | What Part 3 must establish |
| --- | --- | --- | --- | --- |
| SMP (OBS-015: CPU0 only, no panic) | 0002 refused a core whose mailbox slot was non-zero; the ATM7051 ROM writes 0x2222 into its own flag slot, and the first refusal also disabled every later core. [0003](../linux/patches/0003-atm7039s-smp-startup-report.patch) disarms and verifies the slots, treats cores independently, releases an acknowledged domain held in reset, and reports each core's stage. | `verify_smp.py`: nine linked-code scenarios (old code reproduces OBS-015 under the ROM-marker state). QEMU suite: 4-CPU PASS; 2-CPU control gives cpus PARTIAL and the dependent tests BLOCKED. | none | The real mailbox contents at handoff (never measured), whether CPUs 1-3 reach `secondary_init`, then TWD ticks, IPIs and coherency. If a core stops at `armed`/`no-entry`, the CPUs page and the halt screen show its registers. |
| TWD/watchdog windows | Registers disjoint (TWD 0x00-0x0c, watchdog 0x20-0x34), DT windows overlap | review only | n/a | Narrow the watchdog to `<0xb0020620 0x20>` before any kernel has both SMP and the watchdog. |
| RTC (OBS-014: "no RTC device") | `CONFIG_RTC_INTF_SYSFS` missing; the suite also assumed rtc0. Config fixed in `periph.config`; the suite finds the PMIC RTC through its parent and separates not-bound / not-registered / no attributes. Still read-only. | `test_suite_diagnostics`: 8 RTC cases incl. advancing (PASS), static (FAIL), unset date (PARTIAL), OBS-014 state (INCONCLUSIVE). Kernel config checks require the option in PERIPH, SYSTEM, USB. | none | That the PMIC RTC reads a valid, advancing time. If it reads but does not advance, the oscillator question (not touched here) comes back. |
| USB | [0010](../linux/part3/native/0010-linux-atm7039s-usb-phy-lifecycle.patch): the glue is the core's generic USB2 PHY; vendor PHY values after every DWC3 soft reset (core init, resume, gadget connect via `phy_calibrate`); full cleanup on removal. [L0-USB](../linux/system/usb/README.md) profile with `g_serial` and the read-only `oyster-link` server; `tools/oyster_link.py` for Windows/Linux/macOS. | `verify_usb.py`: linked PHY callbacks match the vendor sequence; removal cleanup and reset-failure negative control. `test_oyster_link`: packaged ARM server under qemu-arm on a pty, byte-exact reads, path refusals, malformed input, corrupted/cut-off answers. DT diff and resource review. | none | In order: glue + core bind; enumeration at high speed; COM/ttyACM port; `oyster_link.py hello`; `snapshot`. Open: does CSFTRST clear the analog block; is the vendor GCTL.CORESOFTRESET needed; any SuperSpeed PHY setup for HS device mode; do VBUS/BVALID follow the cable. |
| Diagnostics | BLOCKED status with named prerequisite; wrapped, scrollable details; suite title bar no longer overlaps; kernel errors first with time stamps; `SUITE-JSON` export and `/run/oyster/suite.json`; CI heartbeat parsing ignores torn framebuffer lines but still fails missing, stalled or non-advancing beats. | `test_part3_heartbeats` (with negative controls), `suite_guest.py` (JSON parsed, title position read from the framebuffer), `test_suite_diagnostics` (JSON on every byte). | none | Readability on the 640x480 panel. |

## Packages and approvals

- Rebuilt suite (L0-NATIVE, L0-PERIPH, L0-SMP): new `ramdisk.img` for all three (suite changes); PERIPH and SMP kernels changed; the L0-NATIVE kernel is byte-identical to OBS-013. The OBS-013–015 packages stay the physical reference.
- L0-SYSTEM: rebuilt with the RTC and suite changes. Request still `not-issued`.
- L0-USB: new; `baremetal/recovery/approval-request-l0-usb.json` is `not-issued` and `card.py` refuses it.
- Suggested physical order: L0-SMP (one boot, read the CPUs page or the halt screen), then L0-USB (gives L0-SYSTEM's RTC result and the USB steps in one session, and removes the need for photographs from then on), then L0-SYSTEM if anything in L0-USB needs separating.

## Not done in Part 2

- No networking, file transfer from the card, shell or ADB-like function over USB (deliberately; after the link has physical evidence).
- No combined SMP + peripheral profile (watchdog window first).
- Display timing PARTIAL (OBS-014) not investigated.
- The Windows serial path in `oyster_link.py` is written against kernel32 but has not been executed on Windows; Linux and the protocol are tested.
