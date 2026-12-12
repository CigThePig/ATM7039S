#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build the OpenOyster L0-USB candidate: L0-SYSTEM plus USB device mode and a diagnostics link.

L0-USB is the L0-SYSTEM build (same Buildroot userspace, launcher, suite and read-only card
policy) with three additions, each reviewed here:

  kernel     the 0008 DWC3 glue with the 0010 PHY lifecycle patch, the DWC3 core in
             peripheral mode (high speed) and the legacy serial gadget (g_serial, CDC ACM);
             usb.config. No host mode, networking, mass storage, charger or VBUS control.
  tree       atm7039s-rg35xx-l0-usb.dts: the L0-SYSTEM tree with the USB glue and core
             restored and enabled; nothing else differs.
  userspace  /usr/sbin/oyster-link, a read-only diagnostics server on /dev/ttyGS0 (protocol
             in oyster-link.c), started by /etc/inittab. The package carries the host tool,
             tools/oyster_link.py (Windows, Linux, macOS; standard library only).

    python linux/system/build_userspace.py --out build/userspace
    python linux/system/usb/build_usb.py --userspace build/userspace --out build/system-usb \\
        --oracle research/adb/computational/gamepad-v1.json \\
        --predictions research/adb/computational/evidence/tf1-datapath.json

Outputs as build_system.py, named for L0-USB: ATM7039S-OPENOYSTER-USB.zip,
approval-request-l0-usb.json (inactive), system-checks.json, and oyster-link (the ARM
binary, for tests/test_oyster_link.py).
"""
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import build_system as bs  # noqa: E402
from build_system import fdt, lb, native, require  # noqa: E402

ROOT = bs.ROOT
LIFECYCLE_PATCH = native.HERE / "0010-linux-atm7039s-usb-phy-lifecycle.patch"
LINK_SOURCE = HERE / "oyster-link.c"
HOST_TOOL = ROOT / "tools/oyster_link.py"
INITTAB = HERE.parent / "buildroot/board/rg35xx/overlay/etc/inittab"
# No tty in the id field: init would open /dev/ttyGS0 itself; oyster-link opens (and reopens) it.
LINK_LINE = b"::respawn:/usr/sbin/oyster-link /dev/ttyGS0\n"
GLUE, CORE = "/soc/usb-glue@b040cd00", "/soc/usb-glue@b040cd00/usb@b0400000"
DT_CHANGES_FROM_SYSTEM = {("property-changed", "/:model"), ("node-added", GLUE), ("node-added", CORE)}

SYSTEM_SPEC = bs.SPEC
USB_REQUIRED = ("USB_DWC3_ATM7039S", "USB_DWC3_GADGET", "USB_G_SERIAL", "GENERIC_PHY")
SPEC = dict(
    SYSTEM_SPEC,
    candidate="integrated-system-usb", name="OpenOyster system with USB device mode",
    purpose="L0-SYSTEM plus USB device mode (DWC3 peripheral, CDC ACM serial gadget) and the read-only "
            "oyster-link diagnostics server",
    experiment="L0-USB-device-mode-and-diagnostics-link", tree=HERE / "atm7039s-rg35xx-l0-usb.dts",
    about=("CPU0 system + USB device (serial)", "Card read-only; oyster-link on USB"),
    required=(*SYSTEM_SPEC["required"], *USB_REQUIRED),
    allowed=(*SYSTEM_SPEC["allowed"], "USB_SUPPORT"),
    absent=(*(s for s in SYSTEM_SPEC["absent"] if s not in ("USB_SUPPORT", "USB_DWC3_ATM7039S")),
            "USB", "USB_DWC3_HOST", "USB_DWC3_DUAL_ROLE", "USB_DWC3_OF_SIMPLE", "TYPEC", "USB_ROLE_SWITCH",
            "USB_MASS_STORAGE", "USB_ETH", "USB_CONFIGFS"),
    symbols=(*SYSTEM_SPEC["symbols"], "atm7039s_dwc3_probe", "atm7039s_usb2_power_on", "atm7039s_usb2_calibrate",
             "dwc3_gadget_init", "gserial_alloc_line", "phy_calibrate"),
    no_symbols=(*(s for s in SYSTEM_SPEC["no_symbols"] if s not in ("atm7039s_dwc3_probe", "dwc3_gadget_init")),
                "dwc3_host_init", "fsg_main_thread"),
    strings=(*SYSTEM_SPEC["strings"], b"actions,atm7039s-dwc3", b"actions,phy-calibrate-after-soft-reset"),
    limitations=["Use the verified spare Koriki v1.0 card in TF1. TF2 stays empty.",
                 "Everything in L0-SYSTEM applies: CPU0 only, card read-only, PMIC read-only, no audio or "
                 "networking.",
                 "USB: device mode only, high speed, CDC ACM serial. Connect to a computer, not a charger or "
                 "a host adapter. No host mode, VBUS output, charging or mass storage.",
                 "oyster-link serves the kernel log and contained diagnostic files, including selected /proc and "
                 "/etc entries. It provides read and list operations only.",
                 "The USB glue programs the USB3 power domain, USB PLL, PHY LDO and bias (vendor values); "
                 "unlike L0-SYSTEM, this profile writes those registers.",
                 "Linux power-off is unsupported: use the established POWER-to-recovery procedure."])


def check_tree(native_blob, periph_blob, blob):
    """The L0-SYSTEM checks for everything shared, then exactly the USB nodes on top."""
    with tempfile.TemporaryDirectory() as work:
        system_blob, _ = bs.compile_tree(bs.SYSTEM_TREE, Path(work) / "system.dtb")
    system_diff, _ = SYSTEM_CHECK(native_blob, periph_blob, system_blob)
    require(not fdt.validate(blob), "L0-USB FDT structure is invalid")
    diff = fdt.semantic_diff(fdt.parse(system_blob), fdt.parse(blob))
    got = {(r["change"], r["path"]) for r in diff}
    require(got == DT_CHANGES_FROM_SYSTEM, f"Unexpected L0-USB DT changes from L0-SYSTEM: {sorted(got)}")
    nodes = fdt.parse(blob).nodes
    glue, core = nodes[GLUE], nodes[CORE]
    require(all(k in glue for k in ("compatible", "reg", "reg-names", "#phy-cells", "phandle",
                                    "actions,hs-output-strength")) and
            all(k in core for k in ("compatible", "reg", "interrupts", "dr_mode", "maximum-speed", "phys",
                                    "phy-names")), "USB glue or core node lacks a reviewed property")
    require(fdt.strings(glue["compatible"]) == ["actions,atm7039s-dwc3"] and "status" not in glue and
            fdt.cells(glue["reg"]) == [0xb040cd00, 0x120, 0xb0160080, 4, 0xb0168080, 4, 0xb01b0100, 4] and
            fdt.strings(glue["reg-names"]) == ["phy", "usbpll", "usbecs", "sps"] and
            fdt.cells(glue["#phy-cells"]) == [0] and fdt.cells(glue["actions,hs-output-strength"]) == [2],
            "USB glue node differs from the reviewed one")
    require(fdt.strings(core["compatible"]) == ["snps,dwc3"] and fdt.cells(core["reg"]) == [0xb0400000, 0xcd00] and
            fdt.cells(core["interrupts"]) == [0, 23, 4] and fdt.strings(core["dr_mode"]) == ["peripheral"] and
            fdt.strings(core["maximum-speed"]) == ["high-speed"] and
            fdt.cells(core["phys"]) == fdt.cells(glue["phandle"]) and
            fdt.strings(core["phy-names"]) == ["usb2-phy"] and "actions,phy-calibrate-after-soft-reset" in core,
            "DWC3 core node differs from the reviewed one (peripheral, high speed, glue PHY)")
    review = bs.resource_review(blob)
    require(review["result"] == "PASS", f"Unreviewed resource sharing: {review['overlaps']} {review['shared_interrupts']}")
    return dict(from_system=diff, system_from_periph=system_diff), review


def link_binary(source, kernel):
    """oyster-link, built freestanding (nolibc) with the suite's reviewed flags."""
    out = kernel.parent / "oyster-link"
    cflags = lb.load_lock()["init_cflags"]
    subprocess.run(["clang", *cflags, "-isystem", source / "tools/include/nolibc", "-isystem",
                    kernel / "usr/include", "-isystem", native.INPUT / "nolibc-compat", "-o", out, LINK_SOURCE],
                   check=True)
    data = out.read_bytes()
    require(data[:4] == b"\x7fELF" and b"OYSTER_LINK_PROTOCOL=1" in data and b"/dev/ttyGS0" in data and
            not any(p in data for p in (b"/bin/sh", b"execve", b"/dev/mem", b"/dev/mmcblk", b"/media/")),
            "oyster-link differs from the reviewed read-only server")
    return data


def extra_files(args, source, kernel, members):
    inittab = members["/etc/inittab"]["data"]
    require(inittab == INITTAB.read_bytes() and b"oyster-link" not in inittab, "Target inittab differs from the overlay")
    return {"/usr/sbin/oyster-link": (0o100755, link_binary(source, kernel)),
            "/etc/inittab": (0o100644, inittab + b"# L0-USB: read-only diagnostics link on the USB serial gadget.\n"
                             + LINK_LINE)}


def package_files():
    return {"tools/oyster_link.py": HOST_TOOL.read_bytes(),
            "tools/OYSTER-LINK-README.txt": (HERE / "host-README.txt").read_bytes()}


SYSTEM_CHECK = bs.check_tree


def configure():
    bs.SYSTEM_TREE = bs.TREE
    bs.PROFILE = "L0-USB"
    bs.PACKAGE = "ATM7039S-OPENOYSTER-USB.zip"
    bs.REQUEST = "approval-request-l0-usb.json"
    bs.GUIDE = "linux/system/usb/README.md"
    bs.TREE = SPEC["tree"]
    bs.FRAGMENTS = (bs.FRAGMENT, HERE / "usb.config")
    bs.SERIES = [*bs.SERIES, LIFECYCLE_PATCH]
    bs.SPEC = SPEC
    bs.EXTRA_INPUTS = [LIFECYCLE_PATCH, HERE / "usb.config", LINK_SOURCE, HOST_TOOL, HERE / "host-README.txt",
                       Path(__file__).resolve()]
    bs.check_tree = check_tree
    bs.extra_files = extra_files
    bs.package_files = package_files
    bs.SHARED_WINDOWS[("/soc/clock-controller@b0160000", "/soc/usb-glue@b040cd00")] = \
        "CMU_USBPLL 0xb0160080, USB PLL enables only (devm_ioremap, native/0008 patch)"


if __name__ == "__main__":
    configure()
    bs.main()
