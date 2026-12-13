#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build the OpenOyster L0-MEDIA candidate: L0-USB plus playback and a page-flip framebuffer.

PR #17: L0-MEDIA is built on L0-USB (itself L0-SYSTEM plus USB device mode and the read-only oyster-link
diagnostics server, physically validated in OBS-018), so a MEDIA run can be collected over USB like L0-USB
even if the screen shows nothing. Same Buildroot userspace, launcher, suite and read-only card policy, with
these additions, each reviewed here:

  kernel     0011 on top of the 0007 I2S0/ATC2603C ASoC driver (active-low amplifier,
             headphone detection, trigger-owned transmitter, clean stop/removal) with ALSA,
             0012 on top of the 0009 display driver (inherited pixel-clock readback and
             the driver-owned double-buffered framebuffer /dev/fb1) and 0013, the OBS-019
             correction (console framebuffer first, registration error path); uinput. media.config.
  tree       atm7039s-rg35xx-l0-media.dts: the L0-USB tree with the audio node restored
             and enabled; nothing else differs.
  userspace  the launcher's multimedia programs (apps/*.app): automatic quiet audio checks
             with aplay/amixer, a page-flip test and two SDL 1.2 games from the development
             filesystem on /dev/fb1 with the gamepad as a keyboard; oyster-link as in L0-USB.

    python linux/system/build_userspace.py --out build/userspace
    python linux/system/media/build_media.py --userspace build/userspace --out build/system-media \\
        --oracle research/adb/computational/gamepad-v1.json \\
        --predictions research/adb/computational/evidence/tf1-datapath.json

Outputs as build_system.py, named for L0-MEDIA: ATM7039S-OPENOYSTER-MEDIA.zip,
approval-request-l0-media.json (inactive), system-checks.json.
"""
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import build_system as bs  # noqa: E402
from build_system import fdt, native, require  # noqa: E402

AUDIO_PLAYBACK_PATCH = native.HERE / "0011-linux-atm7039s-audio-playback.patch"
DISPLAY_FLIP_PATCH = native.HERE / "0012-linux-atm7039s-display-flip.patch"
# PR #17 (OBS-019): console framebuffer order and the registration error path of the page-flip framebuffer.
CONSOLE_ORDER_PATCH = native.HERE / "0013-linux-atm7039s-display-console-order.patch"
MEDIA_PATCHES = (AUDIO_PLAYBACK_PATCH, DISPLAY_FLIP_PATCH, CONSOLE_ORDER_PATCH)
APPS = sorted((HERE / "apps").glob("*.app"))
AUDIO = "/soc/audio@b0100000"
DT_CHANGES_FROM_USB = {("property-changed", "/:model"), ("node-added", AUDIO)}
MEDIA_PROGRAMS = ("/usr/bin/oyster-media", "/usr/bin/oyster-tone", "/usr/bin/oyster-padkeys", "/usr/bin/oyster-fbflip",
                  "/usr/bin/aplay", "/usr/bin/amixer")
sys.path.insert(0, str(HERE.parent / "usb"))
import build_usb  # noqa: E402

SYSTEM_SPEC = bs.SPEC


def media_spec(base):
    """L0-MEDIA on top of L0-USB (PR #17): the USB device and oyster-link carry the diagnostics."""
    return dict(
        base,
        candidate="integrated-system-media", name="OpenOyster system with audio playback, page flipping and USB "
                                                 "diagnostics",
        purpose="L0-USB (L0-SYSTEM plus USB device mode and the read-only oyster-link diagnostics server) plus "
                "I2S0/ATC2603C ALSA playback (speaker and headphones), a driver-owned double-buffered framebuffer "
                "and SDL 1.2 workloads",
        experiment="L0-MEDIA-playback-and-presentation", tree=HERE / "atm7039s-rg35xx-l0-media.dts",
        about=("CPU0 system + ALSA + fb1 flip + USB link", "Card read-only; quiet tones; SDL games"),
        required=(*base["required"], "SND_SOC_ATM7039S", "SND_DMAENGINE_PCM", "ATM7039S_DISPLAY_FLIP",
                  "INPUT_UINPUT"),
        allowed=(*base["allowed"], "SOUND"),
        absent=(*(s for s in base["absent"] if s not in ("SOUND", "SND_SOC_ATM7039S")),
                "SND_USB", "SND_SOC_ALL_CODECS"),
        symbols=(*base["symbols"], "atm7039s_audio_probe", "atm7039s_trigger", "amp_apply_locked",
                 "atm_fb_pan", "atm_fb_ioctl", "fb_return_locked",
                 "snd_dmaengine_pcm_trigger"),
        no_symbols=tuple(s for s in base["no_symbols"] if s != "atm7039s_audio_probe"),
        strings=(*base["strings"], b"actions,atm7039s-audio", b"atm7039s-flip", b"Speaker Playback Switch",
                 b"Headphone Jack", b"waiting for the console framebuffer"),
        limitations=["Use the verified spare Koriki v1.0 card in TF1. TF2 stays empty.",
                     "CPU0 only, read-only card and PMIC diagnostics, no networking. The PMIC audio block is active.",
                     "Audio: playback only, 44.1/48 kHz. The driver runs the vendor PMIC audio power-up (DAC, PA, "
                     "anti-pop ramp) at boot; the speaker amplifier is enabled only while a stream plays and the "
                     "speaker switch is on. Test tones are -30 dBFS with the PA at 24/63; keep the volume low.",
                     "Display: the bootloader mode is adopted, not set. The kernel console and launcher use the "
                     "inherited framebuffer (fb0); /dev/fb1 moves the scan-out to driver pages only while it is open; "
                     "closing it returns to the console.",
                     "USB: device mode only, high speed, CDC ACM serial, as L0-USB. oyster-link serves read-only "
                     "diagnostics; the USB glue programs the USB3 power domain, USB PLL, PHY LDO and bias.",
                     "SDL games need openoyster/devfs.squashfs on the card's first partition.",
                     "Linux power-off is unsupported: use the established POWER-to-recovery procedure."])


SPEC = media_spec(SYSTEM_SPEC)


def check_tree(native_blob, periph_blob, blob):
    """The L0-USB checks (which include every L0-SYSTEM check) for everything shared, then the audio node."""
    with tempfile.TemporaryDirectory() as work:
        usb_blob, _ = bs.compile_tree(build_usb.SPEC["tree"], Path(work) / "usb.dtb")
    usb_diff, _ = USB_CHECK(native_blob, periph_blob, usb_blob)
    require(not fdt.validate(blob), "L0-MEDIA FDT structure is invalid")
    diff = fdt.semantic_diff(fdt.parse(usb_blob), fdt.parse(blob))
    got = {(r["change"], r["path"]) for r in diff}
    require(got == DT_CHANGES_FROM_USB, f"Unexpected L0-MEDIA DT changes from L0-USB: {sorted(got)}")
    nodes = fdt.parse(blob).nodes
    audio = nodes[AUDIO]
    periph = fdt.parse(periph_blob).nodes[AUDIO]
    # Identical to the reviewed (disabled) L0-PERIPH node except for its status.
    require({k: v for k, v in audio.items()} == {k: v for k, v in periph.items() if k != "status"} and
            "status" not in audio, "Audio node differs from the reviewed L0-PERIPH node")
    require(fdt.cells(audio["reg"]) == [0xb0100000, 0x34, 0xb01b0000, 0x44] and
            fdt.strings(audio["dma-names"]) == ["tx"], "Audio node resources differ")
    require("interrupts" not in nodes["/soc/i2c@b0174000/pmic@65"] and build_usb.GLUE in nodes,
            "PMIC IRQ present or USB glue missing")
    review = bs.resource_review(blob)
    require(review["result"] == "PASS", f"Unreviewed resource sharing: {review['overlaps']} {review['shared_interrupts']}")
    return dict(from_usb=diff, usb=usb_diff), review


def extra_files(args, source, kernel, members):
    for path in MEDIA_PROGRAMS:
        require(path in members, f"The userspace lacks {path}; rebuild it (build_userspace.py)")
    files = USB_EXTRA(args, source, kernel, members)
    require(b"oyster-link" in files["/etc/inittab"][1], "L0-MEDIA must start oyster-link like L0-USB")
    for path, mode in (("/usr/bin/oyster-home", 0o100755), ("/usr/share/licenses/oyster-home/OFL.txt", 0o100644)):
        require(path in members and members[path]["data"], f"Missing Home component: {path}")
        files[path] = (mode, members[path]["data"])
    files.update({f"/usr/share/oyster/apps/{p.name}": (0o100644, p.read_bytes()) for p in APPS})
    return files


USB_CHECK = USB_EXTRA = None


def configure():
    global USB_CHECK, USB_EXTRA, SPEC
    build_usb.configure()           # L0-SYSTEM -> L0-USB (tree, 0010, usb.config, oyster-link, host tool)
    USB_CHECK, USB_EXTRA = bs.check_tree, bs.extra_files
    usb_inputs = list(bs.EXTRA_INPUTS)
    SPEC = media_spec(build_usb.SPEC)
    bs.PROFILE = "L0-MEDIA"
    bs.PACKAGE = "ATM7039S-OPENOYSTER-MEDIA.zip"
    bs.REQUEST = "approval-request-l0-media.json"
    bs.GUIDE = "linux/system/media/README.md"
    bs.TREE = SPEC["tree"]
    bs.FRAGMENTS = (*bs.FRAGMENTS, HERE / "media.config")
    bs.GUEST_FRAGMENTS = (HERE / "guest-media.config",)
    bs.SERIES = [*bs.SERIES, *MEDIA_PATCHES]
    bs.SPEC = SPEC
    bs.EXTRA_INPUTS = [*usb_inputs, *MEDIA_PATCHES, HERE / "media.config", HERE / "guest-media.config", *APPS,
                       Path(__file__).resolve()]
    bs.check_tree = check_tree
    bs.extra_files = extra_files
    bs.SHARED_WINDOWS[("/gpio@b01b0000", "/soc/audio@b0100000")] = \
        "GPIO/MFP block: amplifier GPIOB8 writes, GPIOA28 and MFP_CTL0 reads (devm_ioremap, native/0007+0011)"


if __name__ == "__main__":
    configure()
    bs.main()
