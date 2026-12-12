# OpenOyster L0-USB (candidate, not approved for physical execution)

**Physical update (OBS-018):** high-speed USB enumeration and Windows oyster-link snapshot PASS; 23 files independently verified, no required missing.
See [physical record](../../../baremetal/physical/2026-12-12-openoyster/README.md). Historical pre-test text below is retained for provenance.

L0-USB is [L0-SYSTEM](../README.md) with USB device mode and a read-only diagnostics link, so results can be copied to a computer instead of photographed. Everything else is L0-SYSTEM unchanged: CPU0, read-only card and PMIC, the launcher and the hardware suite. `build_usb.py` checks that the device tree differs from L0-SYSTEM only by the USB nodes.

| Part | What it is |
| --- | --- |
| Kernel | [0008](../../part3/native/0008-linux-atm7039s-usb-device.patch) DWC3 glue and [0010](../../part3/native/0010-linux-atm7039s-usb-phy-lifecycle.patch) PHY lifecycle; DWC3 peripheral, high speed; legacy serial gadget (`g_serial`, CDC ACM) bound at boot ([usb.config](usb.config)) |
| Tree | [atm7039s-rg35xx-l0-usb.dts](atm7039s-rg35xx-l0-usb.dts): glue and core enabled, the glue is the core's `usb2-phy` |
| Device | [oyster-link](oyster-link.c) on `/dev/ttyGS0`, started from `/etc/inittab`: one request line in, one JSON line out |
| Computer | [tools/oyster_link.py](../../../tools/oyster_link.py), standard-library Python for Windows (COM ports through kernel32), Linux and macOS; packaged with [host-README.txt](host-README.txt) |

## Order of work

1. DWC3 initialisation: glue power, PLL, PHY LDO/bias, core probe (suite *Drivers bound*, glue `state`).
2. High-speed enumeration by a computer (suite *USB device*, `/sys/class/udc/b0400000.usb/state` = `configured`).
3. USB serial gadget: a COM or ttyACM port appears.
4. Command and response: `oyster_link.py hello`.
5. Structured retrieval: `oyster_link.py snapshot DIR` (kernel log, interrupts, memory map, glue state, SMP report, RTC, suite JSON) with a SHA-256 manifest.

Networking, file transfer from the card, a shell or ADB-like functions are deliberately absent until steps 1-5 have physical evidence.

## Hardware sequence and what is still uncertain

The glue follows the vendor 3.10 IC_ATM7059A path: USB3 power domain (SPS_PG_CTL bit 10, acknowledgement bit 14, 5 ms bound, reset held), `CMU_USBPLL |= 0x7f`, USB3 reset pulse, PHY bias, USB3_P0_CTL LDO enable with reference select 3, D+/D- pull-ups cleared. After each core soft reset the analog block and the device-mode USB2 PHY registers on both ports are written again. VBUS and ID are sensed, never overridden; the charger and VBUS supply are not touched. Removal undoes the glue's writes.

Open until the handheld answers:

- whether DCTL.CSFTRST clears the glue's analog registers (the rewrite is harmless if not);
- the vendor's extra GCTL.CORESOFTRESET pulse after the analog writes, which upstream DWC3 does not do;
- whether the SuperSpeed PHY/PIPE side needs setup for high-speed device mode;
- whether USB3_P0_CTL VBUS/BVALID follow the cable (the glue `state` reports them).

## Build and offline checks

```sh
python linux/system/build_userspace.py --out build/userspace
python linux/system/usb/build_usb.py --userspace build/userspace --out build/system-usb \
  --oracle research/adb/computational/gamepad-v1.json \
  --predictions research/adb/computational/evidence/tf1-datapath.json
OYSTER_LINK_BINARY=build/system-usb/oyster-link python -m unittest tests.test_oyster_link
```

`test_oyster_link` runs the packaged ARM `oyster-link` under `qemu-arm` on a pseudo-terminal and drives it with the host tool: byte-exact 1 MiB reads of every byte value, directory listing, refusal of paths outside the diagnostic roots (including `..`), malformed, unknown and overlong requests, and rejection of cut-off or corrupted answers. No USB controller, PHY or gadget is emulated; enumeration needs the handheld.

`approval-request-l0-usb.json` is generated inactive. Physical execution needs owner approval and the established POWER-to-recovery procedure.
