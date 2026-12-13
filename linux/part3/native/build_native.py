#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build the OpenOyster suite package: L0-NATIVE, L0-PERIPH and L0-SMP in one ZIP.

Both profiles boot through the physically used L0 recovery stage and boot
route, run the same suite /init (suite.c) and keep the L0-BENCH 22-row
controller tree with the Koriki rule.

  L0-NATIVE  CPU0. Upstream owl-s500 CMU (clock + reset), owl-dma and owl-mmc
             with the ATM7039S adaptations (0004 patch, read-only SD2/TF1),
             i2c-owl on I2C1 with i2c-dev, dmatest, debugfs.
  L0-PERIPH  CPU0. The L0-NATIVE kernel without MMC or block layer, plus the
             forward-ported vendor PWM, temperature sensor and soft-mode TWD
             watchdog (0005 patch), upstream pwm-backlight on PWM0, and the
             upstream ATC260x MFD on SIRQ2 with the read-only ATC2603C RTC
             and auxiliary ADC (0006 patch), and I2S0 + ATC2603C playback
             forward-ported from the vendor ASoC drivers (0007 patch), and USB
             device mode: the vendor DWC3 glue sequence under the upstream
             DWC3 core with the serial gadget (0008 patch), and the display
             engine/LCDC adopting the bootloader mode (0009 patch).
  L0-SMP     The PR #15 four-core kernel (0002 patch) and DT. No DMA,
             storage, I2C or CMU driver, so first-time coherency is isolated.

Generic ARM guest kernels for the same sources are built for the offline
suite checks (tests/suite_guest.py). They never run on the handheld.

    python linux/part3/native/build_native.py --oracle research/adb/computational/gamepad-v1.json \\
        --predictions research/adb/computational/evidence/tf1-datapath.json --out build/native
"""
import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BENCH = HERE.parent / "bench"
sys.path.insert(0, str(BENCH))
import build_bench as bench  # noqa: E402
from build import (CONTENTS, GAMEPAD_PATCH, PATCH, PATCH_SHA256, SCREEN_FONT, compile_kernel,  # noqa: E402
                   compile_tree, configure, enabled_config, fdt, initramfs, lb, legacy_uimage,
                   linux_artifacts, linux_memory_layout, load, part3_build, require)

PACKAGE = "ATM7039S-OPENOYSTER-SUITE.zip"
WINDOWS_TOOLS = "ATM7039S-OPENOYSTER-WINDOWS.zip"
GUIDE = "baremetal/recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md"
NATIVE_PATCH = HERE / "0004-linux-atm7039s-owl-dma-mmc.patch"
NATIVE_TREE = HERE / "atm7039s-rg35xx-l0-native.dts"
NATIVE_FRAGMENT = HERE / "native.config"
PERIPH_PATCH = HERE / "0005-linux-atm7039s-pwm-tsensor-twd.patch"
PMIC_PATCH = HERE / "0006-linux-atm7039s-atc2603c-rtc-adc.patch"
AUDIO_PATCH = HERE / "0007-linux-atm7039s-audio.patch"
USB_PATCH = HERE / "0008-linux-atm7039s-usb-device.patch"
DISPLAY_PATCH = HERE / "0009-linux-atm7039s-display.patch"
PERIPH_TREE = HERE / "atm7039s-rg35xx-l0-periph.dts"
PERIPH_FRAGMENT = HERE / "periph.config"
GUEST_FRAGMENT = HERE / "tests/guest.config"
SUITE = HERE / "suite.c"
FIRMWARE = ROOT / "evidence/firmware/koriki-v1.0.json"
INPUT = HERE.parent / "input"
PMIC_ADDR, PMIC_CHIP_VER = 0x65, 0xDC  # Koriki #75 I2C1 address; ATC2603C_CHIP_VER (v6.12 atc2603c.h)
# Any of these enabled would let the bring-up reach hardware or data it must not.
FORBIDDEN = ("NET", "MODULES", "DEVMEM", "DEVKMEM", "DEVPORT", "USB_SUPPORT", "MTD", "POWER_RESET",
             "REGULATOR", "MFD_ATC260X", "PINCTRL_S500", "OWL_PM_DOMAINS", "SOUND", "DRM", "SWAP",
             "BLK_DEV_LOOP", "EXT2_FS", "EXT4_FS", "FAT_FS", "VFAT_FS", "MSDOS_FS", "BTRFS_FS", "F2FS_FS",
             "SQUASHFS", "ISO9660_FS", "UDF_FS", "EXFAT_FS", "NTFS3_FS", "CPU_FREQ", "PM", "SUSPEND",
             "ATM7039S_TF1_BENCH", "MMC_SDHCI", "PCI")
PROFILES = {
    "L0-NATIVE": dict(
        candidate="native-drivers", name="OpenOyster native drivers",
        purpose="Native CMU, DMA, read-only TF1 MMC and I2C1 with the suite UI and 17 controls",
        experiment="L0-NATIVE-native-storage-dma-i2c", tree=NATIVE_TREE,
        about=("CPU0, native CMU/DMA/MMC/I2C", "TF1 read-only; PMIC ID read only"),
        required=("CLK_OWL_S500", "RESET_CONTROLLER", "OWL_DMA", "DMATEST", "MMC_OWL", "MMC_BLOCK",
                  "I2C_OWL", "I2C_CHARDEV", "DEBUG_FS", "GPIO_RG35XX_DPAD", "KEYBOARD_GPIO_POLLED"),
        absent=("SMP",),
        symbols=("owl_mmc_request", "atm7039s_dma_interrupt", "owl_i2c_probe",
                 "s500_clk_probe", "dmatest_run_set"),
        no_symbols=("atm7039s_smp_boot_secondary", "tf1_probe", "write_mem"),
        strings=(b"actions,atm7039s-mmc", b"actions,atm7039s-dma", b"atm7039s,read-only"),
        limitations=["Use the verified spare Koriki v1.0 card in TF1. TF2 stays empty.",
                     "Native SD2 driver: reads only; data writes, erase and protect commands are refused "
                     "and the disk is read-only.",
                     "I2C1 reads one PMIC identity register. No PMIC, regulator or charger driver.",
                     "The clock provider preserves unused gates. SD2 sets its identification and data rates.",
                     "TF1 card discovery runs automatically. If DMA idle cannot be confirmed, the suite "
                     "suppresses storage and DMA tests until recovery.",
                     "Use the established POWER-to-recovery procedure."]),
    "L0-PERIPH": dict(
        candidate="forward-ported-peripherals", name="OpenOyster peripherals",
        purpose="Forward-ported PWM backlight, SoC temperature sensor, soft-mode watchdog and read-only PMIC RTC "
                "and ADC, plus display checks with the suite UI",
        experiment="L0-PERIPH-pwm-tsensor-watchdog", tree=PERIPH_TREE,
        about=("CPU0, backlight, TSENSOR, PMIC, display", "Soft watchdog: never resets; no card I/O"),
        required=("CLK_OWL_S500", "PWM_ATM7039S", "BACKLIGHT_PWM", "SENSORS_ATM7039S_TSENSOR",
                  "ATM7039S_TWD_WATCHDOG", "WATCHDOG_SYSFS", "DEBUG_FS", "GPIO_RG35XX_DPAD",
                  "KEYBOARD_GPIO_POLLED", "MFD_ATC260X_I2C", "RTC_DRV_ATC2603C", "RTC_INTF_SYSFS",
                  "ATC2603C_ADC",
                  "SND_SOC_ATM7039S", "SND_SOC_GENERIC_DMAENGINE_PCM", "USB_DWC3_ATM7039S",
                  "USB_DWC3_GADGET", "USB_G_SERIAL", "ATM7039S_DISPLAY", "FB_SIMPLE"),
        # The MFD core and ASoC are reviewed for this profile; regulator, power-off and onkey stay off,
        # and no sound driver other than the 0007 playback port is built.
        allowed=("MFD_ATC260X", "SOUND", "USB_SUPPORT"),
        absent=("SMP", "MMC", "BLOCK", "THERMAL", "WATCHDOG_NOWAYOUT", "WATCHDOG_HANDLE_BOOT_ENABLED",
                "INPUT_ATC260X_ONKEY", "REGULATOR_ATC260X", "POWER_RESET_ATC260X", "CHARGER_MANAGER",
                "SND_DRIVERS", "SND_USB", "SND_SOC_ALL_CODECS", "PINCTRL_OWL",
                "USB", "USB_DWC3_HOST", "USB_DWC3_DUAL_ROLE", "USB_DWC3_OF_SIMPLE", "TYPEC"),
        symbols=("atm7039s_pwm_apply", "atm7039s_ts_read", "atm7039s_wdt_start", "pwm_backlight_probe",
                 "s500_clk_probe", "atc260x_device_probe", "atc2603c_rtc_read_time", "atc2603c_adc_read_raw",
                 "owl_sirq_init", "atm7039s_audio_probe", "dmaengine_pcm_open", "atm7039s_dwc3_probe",
                 "dwc3_gadget_init", "gserial_alloc_line", "atm_disp_probe",
                 "of_get_display_timing"),
        no_symbols=("atm7039s_smp_boot_secondary", "owl_mmc_probe", "tf1_probe", "write_mem",
                    "atc260x_regulator_probe", "atc260x_onkey_probe", "atc2603c_rtc_set_time",
                    "owl_pinctrl_probe", "dwc3_host_init", "owl_sps_probe"),
        strings=(b"actions,atm7039s-pwm", b"actions,atm7039s-tsensor", b"actions,atm7039s-twd-wdt",
                 b"ATM7039S TWD (soft mode)", b"actions,atm7039s-audio", b"actions,atm7039s-dwc3",
                 b"actions,atm7039s-display"),
        limitations=["Use the verified spare Koriki v1.0 card in TF1. TF2 stays empty. No card driver.",
                     "Backlight: PWM0 brightness changes for a few seconds, then returns.",
                     "Watchdog: soft timer mode only. An expiry is counted and logged; it never resets.",
                     "Temperature sensor: read only, no thermal action or trip.",
                     "PMIC: read-only RTC and ADC through the ATC2603C MFD. SIRQ2, regulator, "
                     "power-off, onkey and charging controls are inactive.",
                     "Audio and USB are disabled in the target DT.",
                     "Display: the bootloader mode is adopted, not set. The screen check flips the scan-out "
                     "to colour bars for 4 s and the kernel restores it by itself. No display clock, pad, "
                     "GPIO or power register is written.",
                     "PWM pin mux is inherited from the bootloader.",
                     "Use the established POWER-to-recovery procedure."]),
    "L0-SMP": dict(
        candidate="smp-cores", name="OpenOyster four-core",
        purpose="Secondary CPU startup, coherency, IPIs and local timers with the suite UI",
        experiment="L0-SMP-secondary-cores", tree=bench.SMP_TREE,
        about=("Four Cortex-A9 cores, SCU, TWD", "No DMA, storage or I2C drivers"),
        required=("SMP", "HAVE_ARM_SCU", "HAVE_ARM_TWD", "ARM_ERRATA_764369", "GPIO_RG35XX_DPAD",
                  "KEYBOARD_GPIO_POLLED"),
        absent=("MMC", "DMADEVICES", "I2C", "BLOCK", "CLK_OWL_S500", "HOTPLUG_CPU", "DEBUG_FS"),
        symbols=("atm7039s_smp_boot_secondary", "atm7039s_smp_secondary_init", "atm7039s_smp_prepare_cpus",
                 "atm7039s_smp_report_init", "secondary_startup"),
        no_symbols=("owl_mmc_probe", "owl_dma_probe", "owl_i2c_probe", "tf1_probe", "write_mem"),
        strings=(b"actions,atm7039s-smp", b"rom-wfe-mark"),
        limitations=["Use the verified spare Koriki v1.0 card in TF1. TF2 stays empty.",
                     "Second boot of CPUs 1-3 (OBS-015: CPU0 only). The CPU page shows the startup stage per core.",
                     "No storage, DMA or I2C driver in this kernel.",
                     "If an armed CPU does not acknowledge entry, the boot halts. Recover with POWER.",
                     "Use the established POWER-to-recovery procedure."]),
}
SMP_FRAGMENT = HERE.parent / "smp.config"
NATIVE_DT_CHANGES = {("property-changed", "/:model"), ("node-added", "/losc"), ("node-added", "/aliases"),
                     ("node-removed", bench.DT_PATH), ("node-added", "/soc/clock-controller@b0160000"),
                     ("node-added", "/soc/dma-controller@b0260000"), ("node-added", "/soc/mmc@b0238000"),
                     ("node-added", "/soc/i2c@b0174000")}
PERIPH_DT_CHANGES = {("property-changed", "/:model"), ("property-removed", "/aliases:mmc0"),
                     ("node-removed", "/soc/mmc@b0238000"), ("node-added", "/backlight"),
                     ("node-added", "/soc/pwm@b01b0050"), ("node-added", "/soc/tsensor@b01b00e8"),
                     ("node-added", "/soc/watchdog@b0020600"), ("node-added", "/soc/interrupt-controller@b01b0200"),
                     ("node-added", "/soc/i2c@b0174000/pmic@65"),
                     ("node-added", "/soc/audio@b0100000"), ("node-added", "/soc/usb-glue@b040cd00"),
                     ("node-added", "/soc/usb-glue@b040cd00/usb@b0400000"),
                     ("node-added", "/soc/display@b02e0000"), ("node-added", "/soc/display@b02e0000/panel-timing"),
                     ("property-added", "/chosen/framebuffer@fc00000:phandle")}


def row(data):
    return dict(size=len(data), sha256=lb.sha256(data))


def regions():
    """The catalogued raw regions the Windows preparation checks on the spare card."""
    components = {c["id"]: c for c in load(FIRMWARE)["components"]}
    result = []
    for key in ("early-region.bin", "u-boot.uimage"):
        c = components[key]
        require(c["location"]["kind"] == "disk-region" and c["location"]["size"] == c["size"] and
                c["location"]["offset"] % 512 == 0,
                f"Unexpected catalogue entry {key}")
        result.append(dict(name=key, offset=c["location"]["offset"], bytes=c["size"], sha256=c["sha256"]))
    require(result[0]["offset"] == 4097 * 512, "Loader window no longer starts at the TF1 oracle sector")
    return result


def oracle_header(profile, oracle, digests, spans):
    about1, about2 = PROFILES[profile]["about"]
    lines = [f"/* Generated by build_native.py for {profile}. Sources: linux/part3/tf1/oracle.json, */",
             "/* PR #13 tf1-datapath.json predictions and evidence/firmware/koriki-v1.0.json. */",
             f'#define ATM_SUITE_ABOUT1 "{about1}"', f'#define ATM_SUITE_ABOUT2 "{about2}"',
             '#define SUITE_DISK "/dev/mmcblk0"', '#define SUITE_SYSDISK "/sys/block/mmcblk0"',
             f"#define PMIC_ADDR {PMIC_ADDR:#x}", f"#define PMIC_CHIP_VER {PMIC_CHIP_VER:#x}",
             f"#define TF1_LBA {oracle['lba']}u",
             "static const struct { const char *name; unsigned char sha256[32]; } tf1_classes[] = {"]
    for name, digest in digests.items():
        lines.append(f'\t{{ "{name}", {{ ' + ", ".join(f"0x{v:02x}" for v in bytes.fromhex(digest)) + " } },")
    lines += ["};", "struct region { const char *name; unsigned long offset, bytes; unsigned char sha256[32]; };",
              "static const struct region regions[] = {"]
    for span in spans:
        lines.append(f'\t{{ "{span["name"]}", {span["offset"]}ul, {span["bytes"]}ul, {{ ' +
                     ", ".join(f"0x{v:02x}" for v in bytes.fromhex(span["sha256"])) + " } },")
    return "\n".join(lines + ["};", ""])


def build_suite_init(out, profile, source, kbuild, identity, header):
    directory = out / f"init-{profile.lower()}"
    directory.mkdir()
    (directory / "suite-oracle.h").write_text(header)
    binary = directory / "init"
    cflags = lb.load_lock()["init_cflags"]
    subprocess.run(["clang", *cflags, f'-DATM_BUILD_ID="{identity}"', f'-DATM_SUITE_PROFILE="{profile}"',
                    "-DATM_GRAPHICAL", "-DATM_INTERACTIVE", "-DATM_GAMEPAD",
                    "-isystem", source / "tools/include/nolibc", "-isystem", kbuild / "usr/include",
                    "-isystem", INPUT / "nolibc-compat", "-I", directory, "-o", binary, SUITE], check=True)
    data = binary.read_bytes()
    require(b"ATM7039S-USERSPACE-OK" in data and b"NOT approved for physical execution" in data and
            not any(p in data for p in (b"/dev/mem", b"/dev/atm7039s-tf1", b"/dev/mmcblk0p")),
            "Suite init device paths differ from the reviewed set")
    return data


def check_kernel(profile, source, kernel):
    spec = PROFILES[profile]
    config = kernel / "zip-kernel.config"
    config.write_bytes(subprocess.check_output([source / "scripts/extract-ikconfig",
                                                kernel / "arch/arm/boot/zImage"]))
    cfg = enabled_config(config)
    missing = [s for s in spec["required"] if f"CONFIG_{s}" not in cfg]
    forbidden = [s for s in FORBIDDEN if s not in spec.get("allowed", ())]
    present = [s for s in (*forbidden, *spec["absent"]) if f"CONFIG_{s}" in cfg]
    require(not missing and not present, f"{profile} config: missing {missing}, forbidden {present}")
    nm = subprocess.check_output(["llvm-nm", kernel / "vmlinux"], text=True)
    linked = {line.split()[-1] for line in nm.splitlines()}
    lacking = [s for s in spec["symbols"] if s not in linked]
    extra = [s for s in spec["no_symbols"] if s in linked]
    require(not lacking and not extra,
            f"{profile} linked symbols differ from the reviewed set: missing {lacking}, unexpected {extra}")
    vmlinux = (kernel / "vmlinux").read_bytes()
    require(all(s in vmlinux for s in spec["strings"]), f"{profile} lacks a reviewed match string")
    return dict(config=row(config.read_bytes()), required=spec["required"], absent=[*forbidden, *spec["absent"]])


def check_native_tree(bench_blob, blob):
    require(not fdt.validate(blob), "Native FDT structure is invalid")
    diff = fdt.semantic_diff(fdt.parse(bench_blob), fdt.parse(blob))
    require({(r["change"], r["path"]) for r in diff} == NATIVE_DT_CHANGES, f"Unexpected native DT changes: {diff}")
    nodes = fdt.parse(blob).nodes
    mmc, dma, i2c, cmu = (nodes[p] for p in ("/soc/mmc@b0238000", "/soc/dma-controller@b0260000",
                                              "/soc/i2c@b0174000", "/soc/clock-controller@b0160000"))
    cmu_phandle, = fdt.cells(cmu["phandle"])
    dma_phandle, = fdt.cells(dma["phandle"])
    require(fdt.strings(mmc["compatible"]) == ["actions,atm7039s-mmc", "actions,owl-mmc"] and
            fdt.cells(mmc["reg"]) == [0xb0238000, 0x38] and fdt.cells(mmc["interrupts"]) == [0, 44, 4] and
            fdt.cells(mmc["clocks"]) == [cmu_phandle, 31] and fdt.cells(mmc["resets"]) == [cmu_phandle, 9] and
            fdt.cells(mmc["dmas"]) == [dma_phandle, 4] and fdt.cells(mmc["bus-width"]) == [4] and
            fdt.cells(mmc["max-frequency"]) == [25000000] and
            all(p in mmc for p in ("atm7039s,read-only", "non-removable", "no-sdio", "no-mmc")) and
            not any(p in mmc for p in ("cap-sd-highspeed", "sd-uhs-sdr50", "mmc-ddr-1_8v")),
            "TF1 MMC node differs from the reviewed read-only configuration")
    require(fdt.strings(dma["compatible"]) == ["actions,atm7039s-dma"] and
            fdt.cells(dma["reg"]) == [0xb0260000, 0xd00] and fdt.cells(dma["dma-channels"]) == [12] and
            fdt.cells(dma["clocks"]) == [cmu_phandle, 57], "DMA node differs from the reviewed resources")
    require(fdt.cells(i2c["reg"]) == [0xb0174000, 0x4000] and fdt.cells(i2c["interrupts"]) == [0, 26, 4] and
            fdt.cells(i2c["clocks"]) == [cmu_phandle, 20] and fdt.cells(i2c["clock-frequency"]) == [400000],
            "I2C1 node differs from the reviewed resources")
    require(not any(p.startswith("/soc/i2c@b0174000/") for p in nodes), "No I2C client may be bound")
    return diff


def check_periph_tree(native_blob, blob):
    require(not fdt.validate(blob), "Peripheral FDT structure is invalid")
    diff = fdt.semantic_diff(fdt.parse(native_blob), fdt.parse(blob))
    require({(r["change"], r["path"]) for r in diff} == PERIPH_DT_CHANGES, f"Unexpected peripheral DT changes: {diff}")
    nodes = fdt.parse(blob).nodes
    cmu_phandle, = fdt.cells(nodes["/soc/clock-controller@b0160000"]["phandle"])
    hosc_phandle, = fdt.cells(nodes["/hosc"]["phandle"])
    losc_phandle, = fdt.cells(nodes["/losc"]["phandle"])
    pwm, bl, ts, wdt = (nodes[p] for p in ("/soc/pwm@b01b0050", "/backlight", "/soc/tsensor@b01b00e8",
                                           "/soc/watchdog@b0020600"))
    pwm_phandle, = fdt.cells(pwm["phandle"])
    require(fdt.strings(pwm["compatible"]) == ["actions,atm7039s-pwm"] and
            fdt.cells(pwm["reg"]) == [0xb01b0050, 0x10] and
            fdt.cells(pwm["clocks"]) == [losc_phandle, hosc_phandle, cmu_phandle, 23, cmu_phandle, 24,
                                         cmu_phandle, 25, cmu_phandle, 26] and
            fdt.strings(pwm["clock-names"]) == ["losc", "hosc", "pwm0", "pwm1", "pwm2", "pwm3"],
            "PWM node differs from the reviewed resources")
    require(fdt.strings(bl["compatible"]) == ["pwm-backlight"] and
            fdt.cells(bl["pwms"]) == [pwm_phandle, 0, 50000, 0] and
            fdt.cells(bl["brightness-levels"]) == [0, 1024] and
            fdt.cells(bl["num-interpolated-steps"]) == [1024] and
            fdt.cells(bl["default-brightness-level"]) == [400] and
            not any(p in bl for p in ("enable-gpios", "power-supply")),
            "Backlight node differs from the board DT values")
    require(fdt.strings(ts["compatible"]) == ["actions,atm7039s-tsensor"] and
            fdt.cells(ts["reg"]) == [0xb01b00e8, 0x8] and "interrupts" not in ts,
            "Temperature sensor node differs from the reviewed resources")
    require(fdt.strings(wdt["compatible"]) == ["actions,atm7039s-twd-wdt"] and
            fdt.cells(wdt["reg"]) == [0xb0020600, 0x40, 0xb0160000, 0x20] and
            fdt.cells(wdt["interrupts"]) == [1, 14, 0x101], "Watchdog node differs from the reviewed resources")
    sirq, pmic = nodes["/soc/interrupt-controller@b01b0200"], nodes["/soc/i2c@b0174000/pmic@65"]
    require(fdt.strings(sirq["compatible"]) == ["actions,s500-sirq"] and
            fdt.strings(sirq["status"]) == ["disabled"] and
            fdt.cells(sirq["reg"]) == [0xb01b0200, 0x4] and
            fdt.cells(sirq["interrupts"]) == [0, 13, 4, 0, 14, 4, 0, 15, 4], "SIRQ node differs from the board DT")
    require(fdt.strings(pmic["compatible"]) == ["actions,atc2603c"] and fdt.cells(pmic["reg"]) == [PMIC_ADDR] and
            "actions,diagnostics-only" in pmic and
            not any(p in pmic for p in ("interrupts", "interrupt-parent", "interrupts-extended")) and
            not any(p.startswith("/soc/i2c@b0174000/pmic@65/") for p in nodes),
            "PMIC must remain diagnostics-only without IRQ or regulator subnodes")
    audio = nodes["/soc/audio@b0100000"]
    dma_phandle, = fdt.cells(nodes["/soc/dma-controller@b0260000"]["phandle"])
    require(fdt.strings(audio["status"]) == ["disabled"] and
            fdt.strings(audio["compatible"]) == ["actions,atm7039s-audio"] and
            fdt.cells(audio["reg"]) == [0xb0100000, 0x34, 0xb01b0000, 0x44] and
            fdt.cells(audio["clocks"]) == [cmu_phandle, 48, cmu_phandle, 47, cmu_phandle, 9] and
            fdt.strings(audio["clock-names"]) == ["i2stx", "i2srx", "pll"] and
            fdt.cells(audio["resets"]) == [cmu_phandle, 15] and
            fdt.cells(audio["dmas"]) == [dma_phandle, 7] and fdt.strings(audio["dma-names"]) == ["tx"] and
            fdt.cells(audio["actions,pmic"]) == fdt.cells(pmic["phandle"]) and
            not any(p in audio for p in ("pinctrl-0", "assigned-clocks", "assigned-clock-rates")),
            "Audio node differs from the reviewed resources (I2S0, DRQ 7, no pinctrl, no assigned rates)")
    glue, core = nodes["/soc/usb-glue@b040cd00"], nodes["/soc/usb-glue@b040cd00/usb@b0400000"]
    require(fdt.strings(glue["status"]) == ["disabled"] and
            fdt.strings(glue["compatible"]) == ["actions,atm7039s-dwc3"] and
            fdt.cells(glue["reg"]) == [0xb040cd00, 0x120, 0xb0160080, 0x4, 0xb0168080, 0x4, 0xb01b0100, 0x4] and
            fdt.strings(glue["reg-names"]) == ["phy", "usbpll", "usbecs", "sps"] and
            fdt.cells(glue["resets"]) == [cmu_phandle, 37] and
            fdt.cells(glue["actions,hs-output-strength"]) == [2] and
            fdt.strings(core["compatible"]) == ["snps,dwc3"] and fdt.cells(core["reg"]) == [0xb0400000, 0xcd00] and
            fdt.cells(core["interrupts"]) == [0, 23, 4] and fdt.strings(core["dr_mode"]) == ["peripheral"] and
            fdt.strings(core["maximum-speed"]) == ["high-speed"] and
            not any(p in core or p in glue for p in ("phys", "vbus-supply", "usb-role-switch", "power-domains")),
            "USB nodes differ from the reviewed ones (glue, peripheral-only DWC3, SPI 23, no supplies)")
    disp, timing = nodes["/soc/display@b02e0000"], nodes["/soc/display@b02e0000/panel-timing"]
    fb = nodes["/chosen/framebuffer@fc00000"]
    # Part 3: the OBS-003 handoff mode (CMU_LCDCLK 0x1103 = DEVPLL 600 MHz /7 /4; TIM1/TIM2 porches),
    # whose 16,539 us frame matches OBS-014's measurement. The previous 20 MHz was unreachable.
    panel = {"clock-frequency": 21428571, "hactive": 640, "vactive": 480, "hfront-porch": 20, "hback-porch": 16,
             "hsync-len": 30, "vfront-porch": 5, "vback-porch": 15, "vsync-len": 2, "hsync-active": 0,
             "vsync-active": 0, "de-active": 1, "pixelclk-active": 0}
    require(fdt.strings(disp["compatible"]) == ["actions,atm7039s-display"] and
            fdt.cells(disp["reg"]) == [0xb02e0000, 0x1010, 0xb02a0000, 0x20c, 0xb0160000, 0x28] and
            fdt.strings(disp["reg-names"]) == ["de", "lcdc", "cmu"] and
            fdt.cells(disp["actions,framebuffer"]) == fdt.cells(fb["phandle"]) and
            fdt.cells(fb["reg"]) == [0x0fc00000, 0x0012c000] and fdt.cells(fb["stride"]) == [2560] and
            all(fdt.cells(timing[k]) == [v] for k, v in panel.items()) and set(timing) <= {*panel, "name"} and
            not any(p in disp for p in ("clocks", "resets", "power-domains", "pinctrl-0", "interrupts")),
            "Display node differs from the reviewed one (board DE/LCD0 timing, no clocks, resets or pins)")
    require(not any(p.startswith("/soc/mmc@") for p in nodes), "L0-PERIPH must not describe an MMC host")
    return diff


def recovery_stage(out):
    recovery = bench.recovery_module()
    require(recovery.inventory.main([]) == 0, "Recovery inventory stale")
    stage_dir = out / "stage"
    stages, _ = recovery.build_stage(stage_dir, ("L0",))
    return recovery, stage_dir, stages["L0"]


def assemble(out, profile, kernel, kid, pinned, source, dtb, init_id, init, stage_info, patches):
    recovery, stage_dir, stage = stage_info
    boot = out / profile / "boot"
    boot.mkdir(parents=True)
    (boot / "kernel.dtb").write_bytes(dtb)
    zimage = (kernel / "arch/arm/boot/zImage").read_bytes()
    contents = load(CONTENTS)
    _, gzip = initramfs.build(contents, {"/init": init})
    ramdisk = legacy_uimage.build(gzip, "ramdisk")
    cpio_checks, _ = initramfs.check(ramdisk, contents)
    require(all(r["passed"] for r in cpio_checks), f"initramfs check failed: {cpio_checks}")
    image, plan = recovery.compose("L0", (stage_dir / "rcv-L0.bin").read_bytes(), stage, zimage, kid,
                                   name=f"ATM7039S part3 {profile}")
    bounds = part3_build.composite_layout(
        plan, linux_memory_layout.zimage_info(zimage),
        linux_artifacts.decompressor_measurements(kernel / "arch/arm/boot/compressed/vmlinux"),
        len(gzip), len(dtb) + part3_build.DTB_WINDOW, False)
    require(bounds["result"] == "PASS", f"{profile} placement failed: {bounds}")
    for name, data in {"uImage": image, "ramdisk.img": ramdisk, "uEnv.txt": lb.UENV.read_bytes()}.items():
        (boot / name).write_bytes(data)
    files = {name: (boot / name).read_bytes() for name in part3_build.BOOT_FILES}
    require(files["uEnv.txt"] == lb.UENV.read_bytes(), "The package changes the stock boot route")
    spec = PROFILES[profile]
    entry = dict(id=profile, built=True, name=spec["name"], purpose=spec["purpose"],
                 physical_execution="NOT APPROVED", stage_profile="L0", recovery_build=stage["build_id"],
                 stage_sha256=stage["stage"]["sha256"], composite=plan,
                 boot_files={n: row(d) for n, d in files.items()},
                 init=dict(identity=init_id, sha256=lb.sha256(init), size=len(init), objects={}),
                 kernel=dict(build_identity=kid, zimage_sha256=lb.sha256(zimage),
                             config_sha256=part3_build.fsha(kernel / ".config"), source=pinned,
                             patch_sha256=PATCH_SHA256, patch_series_sha256=patches))
    return entry, files, dict(composite=plan, memory_plan=bounds, initramfs_checks=cpio_checks)


def kernel_identity(pinned, kernel, patches):
    zimage = (kernel / "arch/arm/boot/zImage").read_bytes()
    return part3_build.short_id("kn-", dict(source=pinned, config=part3_build.fsha(kernel / ".config"),
                                            patch=patches, zimage=lb.sha256(zimage)))


def fragment(out, name, *parts):
    path = out / f"{name}.fragment"
    path.write_text("".join(Path(p).read_text() for p in parts))
    return path


def package_windows_tools(out, revision):
    """Bundle the checked-out operator code and exact requests for this build."""
    requests = {f"baremetal/recovery/{name}": (out / name).read_bytes()
                for name in (f"approval-request-{profile.lower()}.json" for profile in PROFILES)}
    tracked = subprocess.check_output(["git", "-C", ROOT, "archive", "--format=zip", revision])
    with zipfile.ZipFile(io.BytesIO(tracked)) as source, zipfile.ZipFile(
            out / WINDOWS_TOOLS, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for member in source.infolist():
            if not member.is_dir() and member.filename not in requests:
                target.writestr(member, source.read(member))
        for name, data in requests.items():
            target.writestr(name, data)
    with zipfile.ZipFile(out / WINDOWS_TOOLS) as target:
        require(target.testzip() is None and "ATM7039S-BareMetal.cmd" in target.namelist() and
                all(target.read(name) == data for name, data in requests.items()),
                "Windows tools or exact suite requests are missing from the operator ZIP")


def build(args):
    args.out.mkdir(parents=True, exist_ok=True)
    require(not any(args.out.iterdir()), "Choose a fresh or empty output directory")
    marker = args.out / "BUILD-INCOMPLETE"
    marker.touch()
    oracle = load(bench.TF1 / "oracle.json")
    gamepad_oracle = load(args.oracle)
    digests = bench.classes(oracle, load(args.predictions))
    spans = regions()
    lock = lb.load_lock()
    env = lb.make_env(lock, "atm7039s-suite")

    print("[1/6] Prepare pinned Linux with the input, Koriki GPIO and native DMA/MMC patches", flush=True)
    source, pinned = bench.prepare_source(args.linux, args.out, oracle, digests)
    for patch in (PATCH, GAMEPAD_PATCH, bench.KORIKI_PATCH, NATIVE_PATCH):
        part3_build.run(["git", "-C", source, "apply", "--whitespace=nowarn", patch])
    base_parts = (lb.FRAGMENT, INPUT / "l0-input.config")
    native_series = [PATCH_SHA256, *(part3_build.fsha(p) for p in (GAMEPAD_PATCH, bench.KORIKI_PATCH, NATIVE_PATCH))]
    periph_series = [*native_series, *(part3_build.fsha(p) for p in (PERIPH_PATCH, PMIC_PATCH, AUDIO_PATCH, USB_PATCH, DISPLAY_PATCH))]
    smp_series = [*periph_series, *(part3_build.fsha(p) for p in bench.SMP_PATCHES)]

    print("[2/6] Compile the L0-NATIVE kernel and its generic guest; apply 0005-0009; compile L0-PERIPH",
          flush=True)
    kernels = {}
    native_env = {**env, "LOCALVERSION": "-atm7039s-native"}
    kernel = args.out / "kernel-native"
    configure(source, kernel, fragment(args.out, "native", *base_parts, NATIVE_FRAGMENT), native_env)
    compile_kernel(source, kernel, args.jobs, native_env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "ARM artifact inspection failed")
    kernels["L0-NATIVE"] = (kernel, native_series, check_kernel("L0-NATIVE", source, kernel))
    guest = args.out / "kernel-guest-native"
    configure(source, guest, fragment(args.out, "guest-native", *base_parts, NATIVE_FRAGMENT,
                                      INPUT / "tests/virt.config", GUEST_FRAGMENT), native_env)
    compile_kernel(source, guest, args.jobs, native_env)
    for patch in (PERIPH_PATCH, PMIC_PATCH, AUDIO_PATCH, USB_PATCH, DISPLAY_PATCH):
        part3_build.run(["git", "-C", source, "apply", "--whitespace=nowarn", patch])
    periph_env = {**env, "LOCALVERSION": "-atm7039s-periph"}
    kernel = args.out / "kernel-periph"
    configure(source, kernel, fragment(args.out, "periph", *base_parts, NATIVE_FRAGMENT, PERIPH_FRAGMENT), periph_env)
    compile_kernel(source, kernel, args.jobs, periph_env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "Peripheral ARM artifact inspection failed")
    kernels["L0-PERIPH"] = (kernel, periph_series, check_kernel("L0-PERIPH", source, kernel))

    print("[3/6] Apply the SMP patch; compile the L0-SMP kernel and its generic guest", flush=True)
    for patch in bench.SMP_PATCHES:
        part3_build.run(["git", "-C", source, "apply", "--whitespace=nowarn", patch])
    smp_env = {**env, "LOCALVERSION": "-atm7039s-smp"}
    kernel = args.out / "kernel-smp"
    configure(source, kernel, fragment(args.out, "smp", *base_parts, SMP_FRAGMENT), smp_env)
    compile_kernel(source, kernel, args.jobs, smp_env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "SMP ARM artifact inspection failed")
    kernels["L0-SMP"] = (kernel, smp_series, check_kernel("L0-SMP", source, kernel))
    guest = args.out / "kernel-guest-smp"
    configure(source, guest, fragment(args.out, "guest-smp", *base_parts, SMP_FRAGMENT,
                                      INPUT / "tests/virt.config", HERE / "tests/guest-smp.config"), smp_env)
    compile_kernel(source, guest, args.jobs, smp_env)

    print("[4/6] Device trees", flush=True)
    base_dtb, _ = compile_tree(bench.BASE_TREE, args.out / "baseline.dtb")
    gamepad_dtb, _ = compile_tree(bench.GAMEPAD_TREE, args.out / "gamepad.dtb")
    bench_dtb, _ = compile_tree(bench.TREE, args.out / "bench.dtb")
    bench.check_tree(base_dtb, gamepad_dtb, bench_dtb, gamepad_oracle)
    trees = {}
    blob, warnings = compile_tree(NATIVE_TREE, args.out / "native.dtb")
    trees["L0-NATIVE"] = (blob, check_native_tree(bench_dtb, blob), warnings)
    native_dtb = blob
    blob, warnings = compile_tree(PERIPH_TREE, args.out / "periph.dtb")
    trees["L0-PERIPH"] = (blob, check_periph_tree(native_dtb, blob), warnings)
    blob, warnings = compile_tree(bench.SMP_TREE, args.out / "smp.dtb")
    smp_diff = fdt.semantic_diff(fdt.parse(bench_dtb), fdt.parse(blob))
    require({(r["change"], r["path"]) for r in smp_diff} ==
            {("property-changed", "/:model"), ("property-added", "/cpus:enable-method"),
             ("node-removed", bench.DT_PATH), ("node-added", "/soc/scu@b0020000"),
             ("node-added", "/soc/timer@b0020600"), ("node-added", "/soc/smp-control@b0168050"),
             ("node-added", bench.TWD_CLOCK), *(("node-added", f"/cpus/cpu@{i}") for i in range(1, 4))},
            f"Unexpected SMP DT changes: {smp_diff}")
    trees["L0-SMP"] = (blob, smp_diff, warnings)

    print("[5/6] Suite init, recovery stage and boot files", flush=True)
    stage_info = recovery_stage(args.out)
    inputs_files = [*lb.IDENTITY_INPUTS, *sorted(HERE.glob("*.py")), SUITE, NATIVE_PATCH, NATIVE_TREE,
                    NATIVE_FRAGMENT, PERIPH_PATCH, PMIC_PATCH, AUDIO_PATCH, USB_PATCH, DISPLAY_PATCH, PERIPH_TREE, PERIPH_FRAGMENT, GUEST_FRAGMENT, BENCH / "init.c", bench.KORIKI_PATCH, bench.TREE,
                    bench.SMP_TREE, SMP_FRAGMENT, *bench.SMP_PATCHES, *sorted(INPUT.glob("*.h")),
                    INPUT / "l0-input.config", bench.GAMEPAD_TREE, PATCH, GAMEPAD_PATCH, CONTENTS,
                    bench.BASE_TREE, SCREEN_FONT, bench.TF1 / "oracle.json", FIRMWARE]
    inputs = {part3_build.rel(p): part3_build.fsha(p) for p in inputs_files}
    inputs["research/adb/computational/gamepad-v1.json"] = part3_build.fsha(args.oracle)
    inputs["research/adb/computational/evidence/tf1-datapath.json"] = part3_build.fsha(args.predictions)
    entries, files, checks = [], {}, {}
    for profile in PROFILES:
        kernel, series, kernel_checks = kernels[profile]
        dtb, dt_diff, warnings = trees[profile]
        kid = kernel_identity(pinned, kernel, series)
        init_id = part3_build.short_id("os-", dict(kernel=kid, inputs=inputs, dtb=lb.sha256(dtb), profile=profile))
        init = build_suite_init(args.out, profile, source, kernel, init_id,
                                oracle_header(profile, oracle, digests, spans))
        entry, boot, layout = assemble(args.out, profile, kernel, kid, pinned, source, dtb, init_id, init,
                                       stage_info, series)
        entries.append(entry)
        files[profile] = boot
        checks[profile] = dict(kernel=kernel_checks, dt_delta_from_bench=dt_diff, dt_warnings=warnings, **layout)

    print("[6/6] Package and check the archive", flush=True)
    revision = lb.git(ROOT, "rev-parse", "HEAD")
    stage = stage_info[2]
    identity = part3_build.short_id("p3-suite-", {e["id"]: dict(files=e["boot_files"], init=e["init"]["identity"],
                                                                 kernel=e["kernel"]["build_identity"])
                                                  for e in entries})
    manifest = dict(schema_version=1, id="atm7039s-part3-profiles-build", build_identity=identity,
                    repository=dict(revision=revision, dirty=bool(lb.git(ROOT, "status", "--porcelain"))),
                    toolchain={name: lb.tool_identity(name) for name in ("clang", "ld.lld", "dtc", "make")},
                    recovery=dict(build_identity=stage["build_id"],
                                  timeout_ms=part3_build.lock()["recovery"]["confirmation_timeout_ms"]),
                    inputs=inputs, profiles=entries, tf1_classes=digests, regions=spans)
    (args.out / "profiles.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    archive_path = args.out / PACKAGE
    members = {f"{p}/boot/{n}": d for p, boot in files.items() for n, d in boot.items()}
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in members.items():
            archive.writestr(zipfile.ZipInfo(path), data, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr(zipfile.ZipInfo("profiles.json"), (args.out / "profiles.json").read_bytes(),
                         compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(archive_path) as archive:
        require(archive.testzip() is None and sorted(archive.namelist()) == sorted([*members, "profiles.json"]) and
                json.loads(archive.read("profiles.json")) == manifest and
                all(archive.read(p) == d for p, d in members.items()), "Invalid suite archive")
    (args.out / "target-checks.json").write_text(json.dumps(checks, indent=2, sort_keys=True) + "\n")
    zip_sha = part3_build.fsha(archive_path)
    for entry in entries:
        spec = PROFILES[entry["id"]]
        request = dict(status="inactive", profile=entry["id"], candidate=spec["candidate"],
                       experiment=spec["experiment"], procedure=GUIDE, source_revision=revision,
                       package_build=identity, recovery_build=stage["build_id"],
                       kernel_build=entry["kernel"]["build_identity"], userspace_build=entry["init"]["identity"],
                       artifact_zip_sha256=zip_sha, boot_files=entry["boot_files"],
                       limitations=spec["limitations"])
        name = f"approval-request-{entry['id'].lower()}.json"
        (args.out / name).write_text(json.dumps(request, indent=2) + "\n")
    package_windows_tools(args.out, revision)
    marker.unlink()
    print(f"{identity} | {zip_sha} | {archive_path}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--linux", type=Path, default=lb.DEFAULT_SRC, help="Clean pinned Linux source")
    parser.add_argument("--oracle", type=Path, required=True, help="PR #13 computational/gamepad-v1.json")
    parser.add_argument("--predictions", type=Path, required=True,
                        help="PR #13 computational/evidence/tf1-datapath.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    args = parser.parse_args()
    for name in ("linux", "oracle", "predictions", "out"):
        setattr(args, name, getattr(args, name).resolve())
    try:
        build(args)
    except (OSError, ValueError, lb.BuildError, part3_build.BuildError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Suite build failed: {error}\n")


if __name__ == "__main__":
    main()
