"""PR #16 part 3 and PR #17: OpenOyster L0-MEDIA build logic, display-timing reconciliation and helpers, without hardware.

- Policy of the media kernel fragment and launcher programs.
- The display panel timing in the shared device tree reproduces the LCDC and CMU registers the
  bootloader left running (OBS-003 snapshot) and the frame period OBS-014 measured.
- Device-tree review of L0-MEDIA with negative controls (needs dtc).
- oyster-tone writes a valid, quiet WAV; oyster-padkeys maps the gamepad's own key codes
  (host compiler; skipped without one).
- card.py refuses L0-MEDIA until an exact request is issued; with ATM7039S_MEDIA_OUTPUT naming a
  finished build, a simulated install and restore of the exact package.
None of this is a hardware test: no claim about audio output, amplifier polarity or page flipping
on the handheld follows from it."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = ROOT / 'linux/system'
MEDIA = SYSTEM / 'media'
sys.path.insert(0, str(ROOT / 'tests'))
import test_part3_operator as part3_operator  # noqa: E402
card = part3_operator.card

_MEDIA_MODULE = []


def media_module():
    if not _MEDIA_MODULE:
        saved_path = list(sys.path)
        with mock.patch.dict(sys.modules):
            for name in ('build', 'build_bench', 'build_native', 'build_system', 'build_media', 'inventory'):
                sys.modules.pop(name, None)
            sys.path.insert(0, str(MEDIA))
            import build_media
            build_media.configure()
            _MEDIA_MODULE.append(build_media)
        sys.path[:] = saved_path
    return _MEDIA_MODULE[0]


def config(path):
    return dict(line.split('=', 1) for line in path.read_text().splitlines() if line.startswith('CONFIG_'))


def snapshot():
    data = json.loads((ROOT / 'evidence/hardware/physical-handoff-snapshot.json').read_text())
    regs = {}

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get('address'), str) and 'raw' in node:
                regs[int(node['address'], 16)] = int(node['raw'], 16)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    return regs


def panel_timing():
    text = (ROOT / 'linux/part3/native/atm7039s-rg35xx-l0-periph.dts').read_text()
    block = text[text.index('panel-timing {'):]
    block = block[:block.index('};')]
    return {k: int(v) for k, v in re.findall(r'([a-z-]+) = <(\d+)>;', block)}


class MediaPolicy(unittest.TestCase):
    def test_fragment_adds_playback_flip_and_uinput_only(self):
        c = config(MEDIA / 'media.config')
        for name in ('SOUND', 'SND', 'SND_SOC', 'SND_SOC_ATM7039S', 'ATM7039S_DISPLAY_FLIP', 'INPUT_UINPUT'):
            self.assertEqual(c.get(f'CONFIG_{name}'), 'y', name)
        for name in ('SND_USB', 'SND_SOC_ALL_CODECS', 'SND_DRIVERS'):
            self.assertEqual(c.get(f'CONFIG_{name}'), 'n', name)
        self.assertFalse([k for k in c if 'USB_SUPPORT' in k or k.startswith('CONFIG_NET') or 'SMP' in k])

    def test_media_script_keeps_levels_low_and_uses_standard_alsa_tools(self):
        script = (SYSTEM / 'oyster/oyster-media').read_text()
        self.assertIn('PA_LEVEL=24', script)
        self.assertEqual(set(re.findall(r'oyster-tone \S+ \d+ \S+ \d+ (-\d+)', script)), {'-30'})
        self.assertIn('PCM=plughw:CARD=$CARD,DEV=0', script)
        self.assertIn('aplay -q -D "$PCM"', script)
        self.assertNotIn('speaker-test', script.split('report()')[0])  # full-scale sine never automatic
        for app in sorted((MEDIA / 'apps').glob('*.app')):
            fields = dict(line.split('=', 1) for line in app.read_text().splitlines())
            self.assertTrue(fields['exec'].startswith('/usr/bin/oyster-media '), app.name)
            self.assertIn(fields['mode'], ('text', 'graphical'), app.name)

    def test_tone_level_is_clamped_in_the_source(self):
        source = (SYSTEM / 'oyster/oyster-tone.c').read_text()
        self.assertIn('if (dbfs > -12.0)', source)

    def test_audio_patch_resolves_the_amplifier_polarity_from_the_board_tree(self):
        board = json.loads((ROOT / 'evidence/batocera-2100-tree.json').read_text())
        found = {}

        def walk(node):
            if isinstance(node, dict):
                if node.get('path', '').endswith('atc260x-audio'):
                    found.update(node['properties'])
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(board)
        self.assertEqual(found['speaker_en_gpios'], [12, 40, 1])      # GPIO 40, OF_GPIO_ACTIVE_LOW
        self.assertEqual(found['earphone_detect_gpios'], [12, 28, 0])  # GPIO 28, level = inserted
        patch = (ROOT / 'linux/part3/native/0011-linux-atm7039s-audio-playback.patch').read_text()
        self.assertIn('writel(want ? v & ~SPEAKER_BIT : v | SPEAKER_BIT', patch)   # low = on
        self.assertIn('a->running && a->spk_switch && !a->headphone && !a->dead', patch)
        # Snapshot at the bootloader handoff: GPIOB8 not driven, GPIOA28 low (no headphone), I2S0 pads.
        regs = snapshot()
        self.assertFalse(regs[0xb01b000c] & (1 << 8))
        self.assertFalse(regs[0xb01b0008] & (1 << 28))
        self.assertEqual(regs[0xb01b0040] & 0x3e, 0)


@unittest.skipUnless(os.name == "posix", "POSIX media shell")
class MixerFailures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        bindir = self.work / "bin"
        bindir.mkdir()
        audio = self.work / "audio"
        audio.mkdir()
        (audio / "state").write_text("paup 0 antipop_words 900\npmic_error 0\n")
        for d in ("asound/RG35XX", "run/oyster"):
            (self.work / d).mkdir(parents=True)
        (self.work / "asound/RG35XX/id").write_text("RG35XX\n")
        original = (SYSTEM / "oyster/oyster-media").read_text()
        for file, local in (("/sys/bus/platform/devices/b0100000.audio", audio), ("/proc/asound", self.work / "asound"),
                            ("/run/oyster", self.work / "run/oyster"), ("/dev/kmsg", self.work / "kmsg")):
            original = original.replace(file, str(local))
        self.script = self.work / "oyster-media"
        self.script.write_text(original)
        helpers = {
            "amixer": """#!/bin/sh
[ "$1" != -q ] || shift
shift 2
case "$2" in
	"iface=MIXER,name='Speaker Playback Switch'") key=switch ;;
	"iface=MIXER,name='PA Playback Volume'") key=level ;;
	"iface=CARD,name='Headphone Jack'") key=jack ;;
	*) exit 3 ;;
esac
case "$1" in
	cset) [ "$key:$FAIL" != level:command ] || exit 4
	      [ "$key:$FAIL" != level:readback ] || exit 0
	      echo "$3" > "$FIXTURE/$key" ;;
	cget) echo "  : values=$(cat "$FIXTURE/$key")" ;;
	*) exit 5 ;;
esac
""",
            "oyster-tone": '#!/bin/sh\ntouch "$FIXTURE/tone-started"\nexit 1\n',
        }
        for name, content in helpers.items():
            path = bindir / name
            path.write_text(content)
            path.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FIXTURE": str(self.work)}
        (self.work / "level").write_text("40\n")
        (self.work / "jack").write_text("off\n")

    def test_command_failure_and_incorrect_readback_both_block_playback(self):
        for failure in ("command", "readback", "missing-headphones"):
            with self.subTest(failure=failure):
                route = "headphone" if failure == "missing-headphones" else "speaker"
                result = subprocess.run(["sh", self.script, "audio", route],
                                        env={**self.env, "FAIL": failure}, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("MEDIA RESULT FAIL", result.stdout)
                self.assertEqual((self.work / "switch").read_text(), "off\n")
                self.assertFalse((self.work / "tone-started").exists())


@unittest.skipUnless(shutil.which("cc") and shutil.which("git"), "needs the native C compiler and Git")
class DriverLifecycle(unittest.TestCase):
    def test_driver_failure_paths_against_modeled_mmio_and_pmic(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            functions = {
                "sound/soc/actions/atm7039s-audio.c": (
                    ("0007-linux-atm7039s-audio.patch", "0011-linux-atm7039s-audio-playback.patch"),
                    ("i2s_update", "i2s_push", "i2s_ramp", "i2s_start", "i2s_stop", "set_rates", "pa_up", "codec_init",
                     "headphone_line", "amp_apply_locked", "codec_idle", "stop_locked", "playback_idle",
                     "atm7039s_prepare", "atm7039s_trigger")),
                "drivers/video/atm7039s-display.c": (
                    ("0009-linux-atm7039s-display.patch", "0012-linux-atm7039s-display-flip.patch",
                     "0013-linux-atm7039s-display-console-order.patch"),
                    ("fb_take_locked", "fb_return_locked")),
            }
            native = ROOT / "linux/part3/native"
            emitted = []
            for name, (patches, symbols) in functions.items():
                source = work / name
                source.parent.mkdir(parents=True)
                for patch in patches:
                    subprocess.run(["git", "apply", "--whitespace=error", f"--include={name}", native / patch],
                                   cwd=work, check=True)
                text = source.read_text()
                defines = r"^#define .*" if name.endswith("audio.c") else r"^#define DE_OVL_BA0.*"
                emitted.extend(re.findall(defines, text, re.M))
                for symbol in symbols:
                    body = re.search(rf"^static [^\n]+ \b{symbol}\(.*?^}}", text, re.M | re.S)
                    self.assertIsNotNone(body, symbol)
                    emitted.append(body.group())
            (work / "media-functions.h").write_text("\n".join(emitted) + "\n")
            harness = MEDIA / "tests/lifecycle.c"
            program = work / "lifecycle"
            subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                            "-I", work, harness, "-o", program], check=True)
            subprocess.run([program], check=True, timeout=10)


class ConsoleOrder(unittest.TestCase):
    """PR #17 (OBS-019): the page-flip framebuffer must never take fb0 from the console framebuffer.

    Source-level checks only; tests/../media/tests/media_emulation.py runs the target kernel in CI."""

    def test_media_is_built_on_usb_with_the_console_order_correction(self):
        media = media_module()
        series = [p.name for p in media.bs.SERIES]
        for name in ('0010-linux-atm7039s-usb-phy-lifecycle.patch', '0011-linux-atm7039s-audio-playback.patch',
                     '0012-linux-atm7039s-display-flip.patch', '0013-linux-atm7039s-display-console-order.patch'):
            self.assertIn(name, series)
        self.assertLess(series.index('0012-linux-atm7039s-display-flip.patch'),
                        series.index('0013-linux-atm7039s-display-console-order.patch'))
        self.assertIn(MEDIA / 'media.config', media.bs.FRAGMENTS)
        self.assertIn(SYSTEM / 'usb/usb.config', media.bs.FRAGMENTS)
        # The 0013 helper is static and inlined: its log string is the build-time marker.
        self.assertIn(b'waiting for the console framebuffer', media.SPEC['strings'])

    def test_patch_defers_probe_and_never_frees_a_registered_framebuffer(self):
        patch = (ROOT / 'linux/part3/native/0013-linux-atm7039s-display-console-order.patch').read_text()
        added = '\n'.join(l[1:] for l in patch.splitlines() if l.startswith('+') and not l.startswith('+++'))
        self.assertIn('device_is_bound', added)
        self.assertIn('-EPROBE_DEFER', added)
        self.assertIn('d->console_node = ret', added)
        # register_framebuffer() can fail after registration (fbcon): unregister before freeing.
        self.assertRegex(added, r'refcount_read\(&info->count\)\)\s*\n\s*unregister_framebuffer\(info\)')
        self.assertRegex(added, r'info->node <= d->console_node')


class DisplayTiming(unittest.TestCase):
    """The corrected panel timing against the registers the bootloader actually left running."""

    def test_panel_timing_reproduces_the_inherited_lcdc_registers(self):
        t, regs = panel_timing(), snapshot()

        def tim(sw, fp, bp):  # vendor lcdchw_set_timings(): (sw-1)[29:20] (fp-1)[19:10] (bp-1)[9:0]
            return (sw - 1) << 20 | (fp - 1) << 10 | (bp - 1)
        self.assertEqual(regs[0xb02a0010], tim(t['hsync-len'], t['hfront-porch'], t['hback-porch']))
        self.assertEqual(regs[0xb02a0014], tim(t['vsync-len'], t['vfront-porch'], t['vback-porch']))
        self.assertEqual(regs[0xb02a0004], (t['vactive'] - 1) << 16 | (t['hactive'] - 1))
        self.assertEqual(regs[0xb02a000c] & 0xf0, 0xe0)  # vsync, hsync, dclk inverted; DE not

    def test_pixel_clock_and_period_match_cmu_and_obs014(self):
        t, regs = panel_timing(), snapshot()
        lcd, dev = regs[0xb0160024], regs[0xb0160004]
        self.assertEqual((lcd >> 12) & 3, 1)                     # DEV_CLK
        self.assertTrue(dev & (1 << 12) and dev & (1 << 8))     # DEVPLL selected and enabled
        pixclk = 6_000_000 * (dev & 0x7f) // (7 if lcd & (1 << 8) else 1) // ((lcd & 0xf) + 1)
        self.assertEqual(pixclk, t['clock-frequency'])
        htotal = t['hactive'] + t['hfront-porch'] + t['hback-porch'] + t['hsync-len']
        vtotal = t['vactive'] + t['vfront-porch'] + t['vback-porch'] + t['vsync-len']
        period = htotal * vtotal * 1e6 / pixclk
        for measured in (16534, 16545):                          # OBS-014 suite and manual test
            self.assertLess(abs(period - measured) / measured, 0.002)
        # The old expectation (20 MHz) is the 17720 us OBS-014 reported as a mismatch.
        self.assertEqual(htotal * vtotal * 1_000_000 // 20_000_000, 17720)  # div_u64 truncates


@unittest.skipUnless(shutil.which('dtc') and shutil.which('cpp'), 'needs dtc')
class MediaTree(unittest.TestCase):
    def test_media_tree_adds_only_the_reviewed_audio_node(self):
        media = media_module()
        tmp = Path(tempfile.mkdtemp(prefix='media-dt-'))
        self.addCleanup(shutil.rmtree, tmp)
        native = media.bs.native
        blobs = [media.bs.compile_tree(t, tmp / f'{i}.dtb')[0] for i, t in enumerate((native.NATIVE_TREE,
                                                                                      native.PERIPH_TREE))]
        blob, _ = media.bs.compile_tree(media.bs.TREE, tmp / 'media.dtb')
        diff, review = media.check_tree(*blobs, blob)
        self.assertEqual(review['result'], 'PASS')
        self.assertEqual({(r['change'], r['path']) for r in diff['from_usb']}, media.DT_CHANGES_FROM_USB)
        # Negative controls: a different DMA request, a requested PMIC IRQ, and an extra audio register window.
        for name, change in (('dma', '&{/soc/audio@b0100000} { dmas = <&dma 8>; };'),
                             ('pmicirq', '&{/soc/i2c@b0174000/pmic@65} { interrupts = <0 32 4>; };'),
                             ('extra', '&{/soc/audio@b0100000} { reg = <0xb0100000 0x100>, <0xb01b0000 0x44>; };')):
            bad = tmp / f'{name}.dts'
            bad.write_text(f'/include/ "{media.bs.TREE}"\n{change}\n')
            with self.subTest(name), self.assertRaises(ValueError):
                bad_blob, _ = media.bs.compile_tree(bad, tmp / f'{name}.dtb')
                media.check_tree(*blobs, bad_blob)


@unittest.skipUnless(shutil.which('cc'), 'needs a host C compiler')
class MediaHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='media-helpers-'))
        self.addCleanup(shutil.rmtree, self.tmp)

    def build(self, name, *libs):
        out = self.tmp / name
        subprocess.run(['cc', '-O2', '-Wall', '-Werror', '-Wno-format-truncation', '-o', out,
                        SYSTEM / f'oyster/{name}.c', *libs], check=True)
        return out

    def test_tone_writes_a_quiet_faded_wav(self):
        tone = self.build('oyster-tone', '-lm')
        for rate in (44100, 48000):
            path = self.tmp / f't{rate}.wav'
            subprocess.run([tone, path, str(rate), '1', '440', '-30'], check=True, capture_output=True)
            with wave.open(str(path)) as w:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()),
                                 (2, 2, rate, rate))
                frames = w.readframes(w.getnframes())
            samples = [int.from_bytes(frames[i:i + 2], 'little', signed=True) for i in range(0, len(frames), 2)]
            self.assertLessEqual(max(map(abs, samples)), round(32767 * 10 ** (-30 / 20)) + 1)
            self.assertEqual(samples[:2], [0, 0])
            self.assertLessEqual(abs(samples[-1]), 50)
        # A loud request is clamped to -12 dBFS; invalid arguments are refused.
        path = self.tmp / 'loud.wav'
        subprocess.run([tone, path, '48000', '1', '440', '0'], check=True, capture_output=True)
        with wave.open(str(path)) as w:
            frames = w.readframes(w.getnframes())
        peak = max(abs(int.from_bytes(frames[i:i + 2], 'little', signed=True)) for i in range(0, len(frames), 2))
        self.assertLessEqual(peak, round(32767 * 10 ** (-12 / 20)) + 1)
        self.assertEqual(subprocess.run([tone, path, '1000'], capture_output=True).returncode, 2)

    def test_padkeys_maps_every_gamepad_code(self):
        self.build('oyster-padkeys')
        source = (SYSTEM / 'oyster/oyster-padkeys.c').read_text()
        codes = {int(c, 16) for c in re.findall(r'linux,code = <(0x[0-9a-f]+)>;',
                                                 (ROOT / 'linux/part3/input/atm7039s-rg35xx-l0-gamepad.dts').read_text())}
        mapped = {0x220: 'BTN_DPAD_UP', 0x221: 'BTN_DPAD_DOWN', 0x222: 'BTN_DPAD_LEFT', 0x223: 'BTN_DPAD_RIGHT',
                  0x130: 'BTN_SOUTH', 0x131: 'BTN_EAST', 0x133: 'BTN_NORTH', 0x134: 'BTN_WEST', 0x136: 'BTN_TL',
                  0x137: 'BTN_TR', 0x138: 'BTN_TL2', 0x139: 'BTN_TR2', 0x13a: 'BTN_SELECT', 0x13b: 'BTN_START',
                  0x13c: 'BTN_MODE'}
        for code in codes - {0x72, 0x73}:   # volume keys are already keyboard keys
            self.assertIn(f'{{ {mapped[code]},', source)

    def test_fbflip_compiles(self):
        self.build('oyster-fbflip')


class MediaOperator(part3_operator.Part3OperatorTool):
    def test_media_is_refused_until_an_exact_request_is_issued(self):
        before = self.card_files()
        self.assertIn('L0-MEDIA', card.PART3_SESSION_PROFILES)
        archive = self.tmp / 'ATM7039S-OPENOYSTER-MEDIA.zip'
        archive.write_bytes(b'any archive')
        with self.assertRaisesRegex(card.Stop, 'not available for owner confirmation'):
            card.prepare_part3(self.args('L0-MEDIA', package=str(archive)), raw=b'')
        self.assertEqual(self.card_files(), before)

    @unittest.skipUnless(os.environ.get('ATM7039S_MEDIA_OUTPUT'), 'set ATM7039S_MEDIA_OUTPUT to a media build')
    def test_built_media_installs_and_restores(self):
        path = Path(os.environ['ATM7039S_MEDIA_OUTPUT'])
        package = path / 'ATM7039S-OPENOYSTER-MEDIA.zip'
        request = path / 'approval-request-l0-media.json'
        original = self.card_files()
        with (mock.patch.object(card, 'L0_MEDIA_REQUEST', request),
              mock.patch.object(card, 'check_tf1_sector', return_value=dict(file='TF1', status='PASS',
                                                                             detail='fixture'))):
            record = card.prepare_part3(self.args('L0-MEDIA', package=str(package)), ask=lambda _: str(self.boot),
                                        raw=b'')
            hashes = json.loads(request.read_bytes())['boot_files']
            self.assertEqual(record['files'], {n: r['sha256'] for n, r in hashes.items()})
            card.restore(self.args(), ask=lambda _: str(self.boot), raw=b'')
        self.assertEqual({k.lower(): v for k, v in self.card_files().items()},
                         {k.lower(): v for k, v in original.items()})


for _name in dir(part3_operator.Part3OperatorTool):
    if _name.startswith('test') and _name not in MediaOperator.__dict__:
        setattr(MediaOperator, _name, None)


if __name__ == '__main__':
    unittest.main()
