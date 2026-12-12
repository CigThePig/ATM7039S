#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""GENERIC ARM EMULATION of the L0-PERIPH forward ports. NOT ATM7039S HARDWARE VALIDATION.

Boots the packaged L0-PERIPH zImage on QEMU vexpress-a9 (Cortex-A9 MPCore, the
same CPU core as the ATM7039S) with linux/emulation/qemu-vexpress-a9-part3.dts
plus these nodes:

  watchdog   the forward-ported TWD driver at QEMU's Cortex-A9 private
             watchdog (0x1e000620, PPI 14). QEMU models it in timer mode with
             a 100 MHz clock and ignores watchdog (reset) mode. The driver's
             CMU page (COREPLL, BUSCLK) is reserved RAM preloaded with
             COREPLL 25 and BUSCLK divider 3, so it derives QEMU's 100 MHz.
  display    the forward-ported DE/LCDC driver with both register blocks on
             reserved RAM pages, preloaded with the values the vendor
             lcdchw/de_atm7059 code writes for the board panel and a
             640x480 ARGB32 layer (computed here). The decode must report
             both blocks as matching. RAM never clears the frame-commit
             bit, so no frame period can be measured and a flip must fail
             safely: the layer address restored, and no other register
             changed (the host compares both pages after the run).
  CMU, PWM   the upstream S500 CMU and the forward-ported PWM, each on a
             reserved RAM page, with pwm-backlight on PWM0 as in L0-PERIPH.
             RAM keeps what is written, so the host reads CMU_PWM0CLK,
             CMU_DEVCLKEN1 and PWM_CTL0 after each brightness step and
             compares them with the vendor pwm-owl arithmetic (computed here,
             independently of the driver).

This checks the drivers' logic, register values and the expiry interrupt. It
cannot check a reset, the ATM7039S clocks, the PWM pin or the screen. The
temperature sensor is not emulated: plain RAM cannot raise its ready bit.

A small /init (periph_init.c) writes "EMU" lines to the kernel log, which the
host reads from guest RAM.

    python linux/part3/native/tests/periph_emulation.py --kernel build/native/kernel-periph \\
        --linux-src build/native/linux-src --out build/native/periph-emulation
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
CMU_SIM = 0x6FD3C000  # TWD clock inputs only
CMU = 0x6FD40000      # upstream S500 CMU, 32 KiB
PWM = 0x6FD48000      # PWM_CTL0-3
LCDC = 0x6FD4C000     # LCD0 (0x20c)
DE = 0x6FD50000       # display engine (0x1010)
FB = 0x6F000000       # the layer address the "bootloader" left (never accessed)
SIZE = 479 << 16 | 639
LCDC_REGS = {0x00: 1 | 2 << 6, 0x04: SIZE, 0x0c: 1 << 13 | 8 << 8 | 0b1110 << 4,
             0x10: 0x01d04c0f, 0x14: 0x0010100e}  # TIM1/TIM2 as read on the handheld (OBS-003)
DE_REGS = {0x1000: 3, 0x100: 1 << 28 | 1 << 20, 0x124: SIZE, 0x400: 1, 0x404: SIZE, 0x408: SIZE,
           0x430: FB, 0x448: 2560 // 8}
COREPLL, BUSCLK = 25, 2 << 20  # 25 x 12 MHz / (2 + 1) = 100 MHz, QEMU's MPCore timer clock
CMU_PWM0CLK, CMU_DEVCLKEN1, PWM0_GATE = 0x70, 0xa4, 1 << 23
OVERLAY = f"""
/include/ "{BASE_DTS}"
/ {{
	reserved-memory {{
		cmu-sim@{CMU_SIM:x} {{
			reg = <{CMU_SIM:#x} 0x1000>;
			no-map;
		}};
		cmu-page@{CMU:x} {{
			reg = <{CMU:#x} 0x8000>;
			no-map;
		}};
		pwm-page@{PWM:x} {{
			reg = <{PWM:#x} 0x1000>;
			no-map;
		}};
		lcdc-page@{LCDC:x} {{
			reg = <{LCDC:#x} 0x1000>;
			no-map;
		}};
		de-page@{DE:x} {{
			reg = <{DE:#x} 0x2000>;
			no-map;
		}};
	}};

	hosc: hosc {{
		compatible = "fixed-clock";
		clock-frequency = <24000000>;
		#clock-cells = <0>;
	}};

	losc: losc {{
		compatible = "fixed-clock";
		clock-frequency = <32768>;
		#clock-cells = <0>;
	}};

	cmu: clock-controller@{CMU:x} {{
		compatible = "actions,s500-cmu";
		reg = <{CMU:#x} 0x8000>;
		clocks = <&hosc>, <&losc>;
		#clock-cells = <1>;
		#reset-cells = <1>;
	}};

	pwm: pwm@{PWM:x} {{
		compatible = "actions,atm7039s-pwm";
		reg = <{PWM:#x} 0x10>;
		clocks = <&losc>, <&hosc>, <&cmu 23>, <&cmu 24>, <&cmu 25>, <&cmu 26>;
		clock-names = "losc", "hosc", "pwm0", "pwm1", "pwm2", "pwm3";
		#pwm-cells = <3>;
	}};

	backlight {{
		compatible = "pwm-backlight";
		pwms = <&pwm 0 50000 0>;
		brightness-levels = <0 1024>;
		num-interpolated-steps = <1024>;
		default-brightness-level = <400>;
	}};

	emu_fb: framebuffer@{FB:x} {{
		compatible = "simple-framebuffer";
		reg = <{FB:#x} 0x12c000>;
		width = <640>;
		height = <480>;
		stride = <2560>;
		format = "a8r8g8b8";
		status = "disabled";
	}};

	display@{DE:x} {{
		compatible = "actions,atm7039s-display";
		reg = <{DE:#x} 0x1010>, <{LCDC:#x} 0x20c>;
		reg-names = "de", "lcdc";
		actions,framebuffer = <&emu_fb>;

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

	watchdog@1e000600 {{
		compatible = "actions,atm7039s-twd-wdt";
		reg = <0x1e000600 0x40>, <{CMU_SIM:#x} 0x20>;
		interrupts = <1 14 0x104>;
	}};
}};
"""
CLASSIFICATION = ("generic ARM emulation (QEMU vexpress-a9 Cortex-A9 private watchdog in timer mode, separate "
                  "device tree, CMU and PWM on reserved RAM pages); NOT ATM7039S hardware validation")
PERIOD_NS, MAX_LEVEL = 50000, 1024


def emu_lines(klog):
    return {m.group(1): (m.group(2) or "").strip() for m in
            (re.search(r"EMU (\S+?)(?: (.*))?$", line) for line in klog) if m}


def vendor_pwm(level):
    """(PWM0CLK, CTL0) by the vendor pwm-owl rules (chip_type 1) for pwm-backlight's duty.

    pwm-backlight keeps the PWM enabled at brightness 0 (no enable GPIO or supply) with duty 0, which the
    vendor encoding cannot express; the port writes the opposite polarity at 100% (bit 20 clear here).
    """
    duty = level * PERIOD_NS // MAX_LEVEL
    hz = min(10**9 // PERIOD_NS, 375000)
    parent, mux = (32768, 0) if hz < 512 else (24000000, 1 << 12)
    whole = (parent + hz // 2) // hz
    prescale = max(1, -(-whole // 1024))
    counter = min(1024, -(-whole // prescale))
    if duty == 0:
        return mux | (prescale - 1), (counter - 1) | (counter - 1) << 10
    comparator = min(max((duty * counter + PERIOD_NS // 2) // PERIOD_NS, 1), counter)
    return mux | (prescale - 1), (counter - 1) | (comparator - 1) << 10 | 1 << 20


def registers(q, work):
    word = lambda a: int.from_bytes(q.read(a, 4, work), "little")  # noqa: E731
    return dict(pwm0clk=word(CMU + CMU_PWM0CLK), devclken1=word(CMU + CMU_DEVCLKEN1), ctl0=word(PWM))


def run(args):
    args.out.mkdir(parents=True)
    work = Path(tempfile.mkdtemp(prefix="atm7039s-periph-"))
    try:
        dts = work / "periph.dts"
        dts.write_text(OVERLAY)
        dtb = args.out / "periph-emulation.dtb"
        sub.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dtb, dts], check=True, cwd=BASE_DTS.parent)
        init = work / "init"
        sub.run(["clang", *lb.load_lock()["init_cflags"], "-isystem", args.linux_src / "tools/include/nolibc",
                 "-isystem", args.kernel / "usr/include", "-isystem", ROOT / "linux/part3/input/nolibc-compat",
                 "-o", init, HERE / "periph_init.c"], check=True)
        _, gz = initramfs.build(json.loads(initramfs.CONTENTS.read_text()), {"/init": init.read_bytes()})
        initrd = work / "initramfs.cpio.gz"
        initrd.write_bytes(gz)
        syms = lge.system_map(args.kernel / "System.map")
        sock = work / "qmp.sock"
        cmd = [args.qemu, "-M", "vexpress-a9", "-cpu", f"cortex-a9,midr={lge.MIDR:#x}", "-m", "256M",
               "-nodefaults", "-display", "none", "-audio", "none", "-serial", "none", "-monitor", "none",
               "-no-reboot", "-kernel", args.kernel / "arch/arm/boot/zImage", "-initrd", initrd, "-dtb", dtb,
               "-qmp", f"unix:{sock},server,nowait",
               "-device", f"loader,addr={CMU_SIM:#x},data={COREPLL:#x},data-len=4",
               "-device", f"loader,addr={CMU_SIM + 0x1c:#x},data={BUSCLK:#x},data-len=4"]
        for base, regs in ((LCDC, LCDC_REGS), (DE, DE_REGS)):
            for off, val in regs.items():
                cmd += ["-device", f"loader,addr={base + off:#x},data={val:#x},data-len=4"]
        version = sub.run([args.qemu, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
        with (args.out / "qemu.log").open("w") as log:
            proc = sub.Popen(cmd, stdout=log, stderr=sub.STDOUT)
            klog, alive, steps, pages = [], False, {}, {}
            try:
                q = lge.QMP(sock)
                deadline = time.monotonic() + args.timeout
                while time.monotonic() < deadline and proc.poll() is None:
                    time.sleep(0.5)
                    recs, _ = linux_printk.decode(lambda a, n: q.read(a, n, work), syms,
                                                  virt_to_phys=lambda v: v - lge.KERNEL_VIRT + lge.RAM_BASE)
                    klog = linux_printk.format_records(recs)
                    for line in klog:  # Each step holds 2.5 s; read the registers once while it holds.
                        m = re.search(r"EMU backlight-step (\S+)$", line)
                        if m and m.group(1) not in steps:
                            steps[m.group(1)] = registers(q, work)
                    if "lcdc" not in pages and any("EMU display-step done" in line for line in klog):
                        pages = dict(lcdc=q.read(LCDC, 0x20c, work), de=q.read(DE, 0x1010, work))
                    if any("EMU DONE" in line or "Kernel panic" in line for line in klog):
                        time.sleep(2)  # The guest must still be running after DONE: no reset.
                        break
                alive = proc.poll() is None
                try:
                    q.cmd("quit")
                except lge.EmulationError:
                    pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    (args.out / "kernel-log.txt").write_text("\n".join(klog) + "\n")
    got = emu_lines(klog)
    bl = {}
    for level, regs in steps.items():
        want = vendor_pwm(400 if level == "boot" else int(level))
        on = bool(regs["devclken1"] & PWM0_GATE)
        bl[level] = dict(registers={k: f"{v:#010x}" for k, v in regs.items()}, gate=on,
                         expected=dict(pwm0clk=f"{want[0]:#010x}", ctl0=f"{want[1]:#010x}"),
                         ok=on and regs["pwm0clk"] & 0x13ff == want[0] and regs["ctl0"] == want[1])
    probe = [line for line in klog if "atm7039s-twd-wdt" in line and "soft mode only" in line]
    disp = [line.split("EMU display ", 1)[1] for line in klog if "EMU display " in line]
    after = " ".join(line.split("EMU display-after ", 1)[1] for line in klog if "EMU display-after " in line)
    changed = {}
    for name, base_regs, length in (("lcdc", LCDC_REGS, 0x20c), ("de", DE_REGS, 0x1010)):
        data = pages.get(name, b"")
        for off in range(0, length if data else 0, 4):
            word = int.from_bytes(data[off:off + 4], "little")
            if word != base_regs.get(off, 0):
                changed[f"{name}+{off:#x}"] = f"{word:#010x}"
    # RAM keeps the frame-commit bit (PATH_CTL bit 29) the driver set; nothing else may differ.
    expected_changes = {"de+0x100": f"{DE_REGS[0x100] | 1 << 29:#010x}"}
    expiry = [line for line in klog if "soft expiry 1 (no reset: soft mode)" in line]
    checks = {
        "probe at 390625 ticks/s": bool(probe) and "390625 ticks/s" in probe[0],
        "identity is soft mode": got.get("identity") == "ATM7039S TWD (soft mode)",
        "idle at probe": got.get("boot_control", "").startswith("0x00000000"),
        "time left 2-3 s after 1 s of 4": got.get("timeleft-after-1s") in ("2", "3"),
        "magic close stops it": got.get("state-running") == "active" and
                                got.get("state-after-magic-close") == "inactive",
        "pings prevent expiry": got.get("expiries-before") == "0" and got.get("expiries-after-pings") == "0",
        "missed ping: one soft expiry": got.get("expiries-after-no-ping") == "1" and len(expiry) == 1,
        "no reset, no panic": alive and "DONE" in got and not any("Kernel panic" in line for line in klog),
        "display: the handheld TIM1/TIM2 (OBS-003) decode as the DT mode": any(d.startswith("lcdc match ") for d in disp),
        "display: DE layer decoded as the framebuffer": any(d.startswith("de match ") for d in disp) and
                                                        any(f"ba0 {FB:#010x} str 0x00000140" in d for d in disp),
        "display: DT frame period 16.5 ms (OBS-014 measured 16,534); none measured without hardware": any(
            "period_us 0 expected_us 16539 " in d for d in disp),
        "display: commit timeout never changes the scan-out address": got.get("display-flip") == "refused" and
                                                                    "flipped 0 flips 0 restores 0 latch_timeouts 1" in after,
        "display: no register written except the commit bit": bool(pages) and changed == expected_changes,
        "backlight at boot: default 400 on PWM0": bl.get("boot", {}).get("ok", False) and got.get("bl-boot") == "400",
        "backlight 100, 1024, 0 (constant off), 400: CMU and PWM_CTL0 as the vendor": set(bl) == {"boot", "100", "1024", "0", "400"} and
                                                                      all(v["ok"] for v in bl.values()),
    }
    result = dict(classification=CLASSIFICATION, qemu=version, kernel_zimage_sha256=lb.sha256(
        (args.kernel / "arch/arm/boot/zImage").read_bytes()), dtb_sha256=lb.sha256(dtb.read_bytes()),
        observations=got, probe=probe, display=dict(state=disp, after=after, changed=changed), backlight=bl, checks=checks, result="PASS" if all(checks.values()) else "FAIL")
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return result["result"] == "PASS"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kernel", type=Path, required=True, help="L0-PERIPH kernel build directory")
    parser.add_argument("--linux-src", type=Path, required=True, help="Patched Linux source (nolibc headers)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--timeout", type=int, default=120)
    options = parser.parse_args()
    for name in ("kernel", "linux_src", "out"):
        setattr(options, name, getattr(options, name).resolve())
    sys.exit(0 if run(options) else 1)
