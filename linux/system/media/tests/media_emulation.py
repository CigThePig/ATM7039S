#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""GENERIC ARM EMULATION of the L0-MEDIA target kernel's console handoff. NOT ATM7039S HARDWARE VALIDATION.

OBS-019: L0-MEDIA stayed on "R3: STARTING LINUX". In the tested kernel the page-flip framebuffer (0012) was
registered before simplefb (atm7039s-display.o links before drivers/video/fbdev/, both device_initcall), became
fb0, refused fbcon's fb_open(info, 0) and so left the kernel with no framebuffer console at all: simplefb, fb1,
is never taken over because fbcon only takes over the framebuffer that registers as fb0. The generic guest and the
L0-PERIPH forward-port emulation could not see this: the first runs a different kernel and tree, the second keeps
its simple-framebuffer disabled and its kernel has no page-flip framebuffer.

This boots the packaged L0-MEDIA *target* kernel (the ATM7039S zImage, not the guest kernel) on QEMU vexpress-a9
with linux/emulation/qemu-vexpress-a9-part3.dts, whose /chosen simple-framebuffer is enabled as on the handheld,
plus the display node with the DE and LCDC register blocks on reserved RAM pages describing an enabled ARGB32
layer that scans out of that framebuffer (the values the L0-PERIPH emulation uses, with BA0 at the simplefb
address). A small /init (media_init.c) reports the framebuffer owners, the bound consoles, the display state and
what opening each framebuffer does. The host also reads the guest framebuffer: the kernel console must be drawn
on the inherited framebuffer, which is what the owner looks at.

RAM never clears the frame-commit bit, so opening the page-flip framebuffer must fail safely (the scan-out
address is restored); the audio node and the PMIC are absent (no I2C PMIC in QEMU).

    python linux/system/media/tests/media_emulation.py --kernel build/system-media/kernel-system \\
        --linux-src build/system-media/linux-src --out build/system-media/media-emulation

With --expect-defect the checks describe the OBS-019 failure instead (negative control for the tested kernel).
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess as sub
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import initramfs  # noqa: E402
import linux_build as lb  # noqa: E402
import linux_generic_emulation as lge  # noqa: E402
import linux_printk  # noqa: E402

BASE_DTS = ROOT / "linux/emulation/qemu-vexpress-a9-part3.dts"
LCDC = 0x6FD4C000     # LCD0 (0x20c)
DE = 0x6FD50000       # display engine (0x1010)
FB = lge.FB           # the base tree's /chosen simple-framebuffer (the inherited console framebuffer)
SIZE = 479 << 16 | 639
LCDC_REGS = {0x00: 1 | 2 << 6, 0x04: SIZE, 0x0c: 1 << 13 | 8 << 8 | 0b1110 << 4,
             0x10: 0x01d04c0f, 0x14: 0x0010100e}  # TIM1/TIM2 as read on the handheld (OBS-003)
DE_REGS = {0x1000: 3, 0x100: 1 << 28 | 1 << 20, 0x124: SIZE, 0x400: 1, 0x404: SIZE, 0x408: SIZE,
           0x430: FB, 0x448: 2560 // 8}
OVERLAY = f"""
/include/ "{BASE_DTS}"
/ {{
	reserved-memory {{
		lcdc-page@{LCDC:x} {{
			reg = <{LCDC:#x} 0x1000>;
			no-map;
		}};
		de-page@{DE:x} {{
			reg = <{DE:#x} 0x2000>;
			no-map;
		}};
	}};

	display@{DE:x} {{
		compatible = "actions,atm7039s-display";
		reg = <{DE:#x} 0x1010>, <{LCDC:#x} 0x20c>;
		reg-names = "de", "lcdc";
		actions,framebuffer = <&{{/chosen/framebuffer@{FB:x}}}>;

		panel-timing {{
			clock-frequency = <21428571>;
			hactive = <640>;
			vactive = <480>;
			hfront-porch = <20>;
			hback-porch = <16>;
			hsync-len = <30>;
			vfront-porch = <5>;
			vback-porch = <15>;
			vsync-len = <2>;
			hsync-active = <0>;
			vsync-active = <0>;
			de-active = <1>;
			pixelclk-active = <0>;
		}};
	}};
}};
"""
CLASSIFICATION = ("generic ARM emulation (QEMU vexpress-a9 running the L0-MEDIA target zImage with a separate "
                  "device tree; display registers on reserved RAM pages); NOT ATM7039S hardware validation")


def emu_lines(klog):
    out = {}
    for line in klog:
        m = re.search(r"EMU (\S+?)(?: (.*))?$", line)
        if m:
            out.setdefault(m.group(1), []).append((m.group(2) or "").strip())
    return out


def boot(args, work):
    dts = work / "media.dts"
    dts.write_text(OVERLAY)
    dtb = args.out / "media-emulation.dtb"
    sub.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dtb, dts], check=True, cwd=BASE_DTS.parent)
    init = work / "init"
    sub.run(["clang", *lb.load_lock()["init_cflags"], "-isystem", args.linux_src / "tools/include/nolibc",
             "-isystem", args.kernel / "usr/include", "-isystem", ROOT / "linux/part3/input/nolibc-compat",
             "-o", init, HERE / "media_init.c"], check=True)
    _, gz = initramfs.build(json.loads(initramfs.CONTENTS.read_text()), {"/init": init.read_bytes()})
    initrd = work / "initramfs.cpio.gz"
    initrd.write_bytes(gz)
    syms = lge.system_map(args.kernel / "System.map")
    sock = work / "qmp.sock"
    cmd = [args.qemu, "-M", "vexpress-a9", "-cpu", f"cortex-a9,midr={lge.MIDR:#x}", "-m", "256M",
           "-nodefaults", "-display", "none", "-audio", "none", "-serial", "none", "-monitor", "none",
           "-no-reboot", "-kernel", args.kernel / "arch/arm/boot/zImage", "-initrd", initrd, "-dtb", dtb,
           "-qmp", f"unix:{sock},server,nowait"]
    for base, regs in ((LCDC, LCDC_REGS), (DE, DE_REGS)):
        for off, val in regs.items():
            cmd += ["-device", f"loader,addr={base + off:#x},data={val:#x},data-len=4"]
    version = sub.run([args.qemu, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    klog, fb, alive = [], b"", False
    with (args.out / "qemu.log").open("w") as log:
        proc = sub.Popen(cmd, stdout=log, stderr=sub.STDOUT)
        try:
            q = lge.QMP(sock)
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.5)
                recs, _ = linux_printk.decode(lambda a, n: q.read(a, n, work), syms,
                                              virt_to_phys=lambda v: v - lge.KERNEL_VIRT + lge.RAM_BASE)
                klog = linux_printk.format_records(recs)
                if any("EMU DONE" in line or "Kernel panic" in line for line in klog):
                    time.sleep(1.5)  # let fbcon draw the last lines
                    break
            fb = q.read(FB, lge.FB_SIZE, work)
            alive = proc.poll() is None
            try:
                q.cmd("quit")
            except lge.EmulationError:
                pass
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    return dict(klog=klog, fb=fb, alive=alive, dtb=dtb, version=version)


def run(args):
    args.out.mkdir(parents=True)
    work = Path(tempfile.mkdtemp(prefix="atm7039s-media-"))
    try:
        b = boot(args, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    klog = b["klog"]
    (args.out / "kernel-log.txt").write_text("\n".join(klog) + "\n")
    screen = lge.screen_text(b["fb"], lge.font_glyphs(args.linux_src)) if b["fb"] else []
    (args.out / "screen-final.txt").write_text("\n".join(screen) + "\n")
    if b["fb"]:
        lge.png(b["fb"], args.out / "framebuffer-final.png")
    got = emu_lines(klog)
    first = lambda key: (got.get(key) or ["?"])[0]  # noqa: E731
    joined = "\n".join(klog)
    state = " ".join(got.get("display", []))
    fbcon_bound = any("frame buffer" in n for n in (first("vtcon0-name"), first("vtcon1-name"))) and \
        (("frame buffer" in first("vtcon1-name") and first("vtcon1-bind") == "1") or
         ("frame buffer" in first("vtcon0-name") and first("vtcon0-bind") == "1"))
    text_on_screen = sum(1 for line in screen if len(line.strip()) >= 8)
    common = {
        "the target kernel reached /init and reported": "start" in got and "DONE" in got,
        "no kernel panic, oops or BUG": b["alive"] and not any(k in joined for k in ("Kernel panic", "Oops", "BUG:")),
    }
    if args.expect_defect:
        checks = {
            **common,
            "defect reproduced: the page-flip framebuffer is fb0": first("fb0-name") == "atm7039s-flip",
            "defect reproduced: simplefb is fb1": first("fb1-name") == "simple",
            "defect reproduced: fbcon bound to no framebuffer": not fbcon_bound and
                                                                "switching to colour frame buffer device" not in joined,
            "defect reproduced: no kernel text on the inherited framebuffer": text_on_screen == 0,
            "defect reproduced: fb0 stays registered after the driver released it (state: fb none)":
                "fb none " in state,
        }
    else:
        checks = {
            **common,
            "simplefb (the inherited framebuffer) is fb0": first("fb0-name") == "simple",
            "the page-flip framebuffer is fb1": first("fb1-name") == "atm7039s-flip",
            "fbcon took over simplefb": fbcon_bound and "switching to colour frame buffer device" in joined,
            "kernel console text drawn on the inherited framebuffer": text_on_screen >= 5,
            "display driver registered the page-flip framebuffer after the console framebuffer":
                "page-flip framebuffer fb1; console framebuffer fb0" in joined and "node 1 console_node 0" in state,
            "/dev/fb0 opens as the inherited framebuffer": first("open-fb0") == "id simple",
            "/dev/fb1 refuses when the commit cannot latch (RAM), scan-out address kept":
                first("open-fb1").startswith("error ") and
                "owns 0 stuck 0" in " ".join(got.get("display-after", [])),
        }
    result = dict(classification=CLASSIFICATION, qemu=b["version"], mode="expect-defect" if args.expect_defect else
                  "corrected", kernel_zimage_sha256=lb.sha256((args.kernel / "arch/arm/boot/zImage").read_bytes()),
                  dtb_sha256=lb.sha256(b["dtb"].read_bytes()), observations=got, screen_text_rows=text_on_screen,
                  screen_head=screen[:6], checks=checks, result="PASS" if all(checks.values()) else "FAIL")
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return result["result"] == "PASS"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kernel", type=Path, required=True, help="L0-MEDIA target kernel build directory")
    parser.add_argument("--linux-src", type=Path, required=True, help="Patched Linux source (nolibc, font)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--expect-defect", action="store_true", help="negative control: the OBS-019 kernel")
    options = parser.parse_args()
    for name in ("kernel", "linux_src", "out"):
        setattr(options, name, getattr(options, name).resolve())
    sys.exit(0 if run(options) else 1)
