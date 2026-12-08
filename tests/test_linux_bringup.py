"""PR #12 part 1: physical-evidence validation, reconciliation and Linux bring-up foundation (no firmware needed).

Negative controls are part of every group: corrupted captures, malformed device trees, unsafe memory layouts,
forbidden configuration symbols and counter failures must be detected, not only good inputs accepted.
"""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import fdt_tool  # noqa: E402
import linux_dt_check as dtc_check  # noqa: E402
import linux_kconfig_check as kc  # noqa: E402
import linux_memory_layout as ml  # noqa: E402
import physical_evidence as pe  # noqa: E402
import physical_reconciliation as pr  # noqa: E402
import timer_wrap as tw  # noqa: E402

RAW = pe.RAW
HAVE_DTC = shutil.which('dtc') is not None


def load_ctx():
    if not hasattr(load_ctx, 'cache'):
        load_ctx.cache = pe.validate()
    return load_ctx.cache


def reseal(body):
    """Recompute the capture trailer so a deliberate inner corruption reaches the inner check."""
    body = bytearray(body)
    length = len(body)
    struct.pack_into('<I', body, 60, length)
    return bytes(body) + hashlib.sha256(bytes(body)).digest()


class CaptureValidationTests(unittest.TestCase):
    def setUp(self):
        self.raw = (RAW / 'capture.bin').read_bytes()
        self.inv = pe.load_inventory()

    def test_every_published_check_passes(self):
        rows, ctx = load_ctx()
        failed = [r for r in rows if not r['passed']]
        self.assertEqual(failed, [])
        self.assertGreaterEqual(len(rows), 40)

    def test_identity_and_counts(self):
        p = pe.parse_capture(self.raw, self.inv)
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(), pe.PINNED['capture_sha256'])
        self.assertEqual((p['capture_id'], p['build_id'], len(p['records'])), ('55db8f55', 'd2-7433e5718b802', 667))
        first, repeats = pe.initial_and_repeats(p)
        self.assertEqual((len(first), len(repeats)), (662, 5))
        self.assertEqual(sorted({r['id'] for r in repeats}), ['gtimer.cnt_lo', 'timer.t0_val', 'timer.t1_val'])

    def test_corrupted_trailer_is_rejected(self):
        bad = bytearray(self.raw)
        bad[100] ^= 1
        with self.assertRaisesRegex(pe.EvidenceError, 'trailer'):
            pe.parse_capture(bytes(bad), self.inv)

    def test_truncated_and_foreign_inputs_are_rejected(self):
        with self.assertRaises(pe.EvidenceError):
            pe.parse_capture(self.raw[:-1], self.inv)
        with self.assertRaisesRegex(pe.EvidenceError, 'magic'):
            pe.parse_capture(b'XXXX' + self.raw[4:], self.inv)
        with self.assertRaises(pe.EvidenceError):
            pe.parse_capture(b'', self.inv)

    def test_record_index_outside_inventory_is_rejected(self):
        body = bytearray(self.raw[:-32])
        struct.pack_into('<H', body, 64, 9999)
        with self.assertRaisesRegex(pe.EvidenceError, 'outside the inventory'):
            pe.parse_capture(reseal(body), self.inv)

    def test_duplicate_sample_is_rejected(self):
        body = bytearray(self.raw[:-32])
        body[64 + 12:64 + 24] = body[64:76]          # record 1 := record 0 (same measurement, same sample)
        with self.assertRaisesRegex(pe.EvidenceError, 'duplicate sample'):
            pe.parse_capture(reseal(body), self.inv)

    def test_unknown_status_is_rejected(self):
        body = bytearray(self.raw[:-32])
        body[64 + 2] = 200
        with self.assertRaisesRegex(pe.EvidenceError, 'unknown status'):
            pe.parse_capture(reseal(body), self.inv)

    def test_blob_crc_mismatch_is_rejected(self):
        p = pe.parse_capture(self.raw, self.inv)
        nrec = len(p['records'])
        off = 64 + 12 * nrec + 16                     # first blob's data
        body = bytearray(self.raw[:-32])
        body[off] ^= 0xff
        with self.assertRaisesRegex(pe.EvidenceError, 'CRC-32'):
            pe.parse_capture(reseal(body), self.inv)

    def test_wrong_inventory_is_detected(self):
        text = (pe.DIAG / 'measurements.json').read_text().replace('"schema_version": 1', '"schema_version": 1 ', 1)
        rows, _ = pe.validate(inventory_text=text, run_git=False)
        failed = {r['check'] for r in rows if not r['passed']}
        self.assertIn('inventory tag of the measurement definitions', failed)

    def test_missing_published_blob_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            shutil.copytree(pe.PHYS, d / 'p')
            (d / 'p' / 'raw' / 'ram-afi.bin').unlink()
            rows, _ = pe.validate(phys_dir=d / 'p', run_git=False)
        failed = [r['check'] for r in rows if not r['passed']]
        self.assertEqual(failed, ['published ram-afi.bin equals the capture bytes'])

    def test_tampered_register_text_is_detected(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / 'p'
            shutil.copytree(pe.PHYS, d)
            t = (d / 'diag2-register-values.txt').read_text().replace('0: 0 0 3800000', '0: 0 1 3800000')
            (d / 'diag2-register-values.txt').write_text(t)
            rows, _ = pe.validate(phys_dir=d, run_git=False)
        self.assertIn('published register text equals capture initial samples', [r['check'] for r in rows if not r['passed']])


class ComparisonTests(unittest.TestCase):
    def test_corrected_and_historical_counts(self):
        rows, ctx = load_ctx()
        self.assertEqual(ctx['corrected']['counts'], dict(sorted(pe.PINNED['corrected_counts'].items())))
        self.assertEqual(ctx['historical']['counts'], dict(sorted(pe.PINNED['historical_counts'].items())))
        self.assertEqual(tuple(ctx['corrected']['unexpected']), pe.PR11_UNEXPECTED)

    def test_classification_rules(self):
        ok = dict(status='ok', raw=5)
        self.assertEqual(pe.classify('gtimer.cnt_lo', ok, None), 'expected-dynamic')
        self.assertEqual(pe.classify('x.y', ok, dict(status='ok', value='0x5', provenance='model')), 'exact-match')
        self.assertEqual(pe.classify('x.y', ok, dict(status='ok', value='0x5', provenance='UNMODELLED')), 'model-limitation')
        self.assertEqual(pe.classify('x.y', ok, dict(status='ok', value='0x6', provenance='model')), 'unexpected-discrepancy')
        self.assertEqual(pe.classify('i2c1.cmd', dict(status='ok', raw=0x0f35), dict(status='ok', value='0x8f35', provenance='m')),
                         'masked-match')
        self.assertEqual(pe.classify('x.y', dict(status='skipped-gate', raw=0), None), 'unsupported-physical')
        self.assertEqual(pe.classify('x.y', dict(status='timeout', raw=0), None), 'capture-failure')
        self.assertEqual(pe.classify('x.y', None, None), 'unresolved')
        # A model limitation is never counted as a prediction, whatever the physical value.
        self.assertNotEqual(pe.classify('pmic.fw_use0', dict(status='ok', raw=0),
                                        dict(status='ok', value='0x0', provenance='UNMODELLED (no prediction)')), 'exact-match')


class ReconciliationTests(unittest.TestCase):
    def test_generated_evidence_is_current(self):
        rows, ctx = load_ctx()
        out = pr.build_all(rows, ctx)
        for path, doc in out.items():
            self.assertEqual(json.loads(path.read_text()), json.loads(json.dumps(doc)), path.name)

    def test_discrepancy_masks_and_categories(self):
        d = json.loads((pe.OUT / 'physical-discrepancy-analysis.json').read_text())
        self.assertEqual([x['id'] for x in d['discrepancies']], list(pe.PR11_UNEXPECTED))
        for x in d['discrepancies']:
            p, e = int(x['physical'], 16), int(x['expected'], 16)
            self.assertEqual(int(x['differing_mask'], 16), p ^ e)
            self.assertEqual(x['differing_bits'], [i for i in range(32) if (p ^ e) >> i & 1])
            self.assertIn(x['classification'], pr.CLASSIFICATIONS)
            self.assertIn(x['linux_priority'], pr.PRIORITIES)
        self.assertEqual(d['summary']['blocks_initial_linux_boot'], [])
        self.assertEqual(sum(d['summary']['classification'].values()), 26)

    def test_bit_helpers(self):
        self.assertEqual(pr.bits(0x80000001), [0, 31])
        self.assertEqual(pr.bits(0), [])
        self.assertEqual(pr.decode('cp15.sctlr', 0x00c5087a)['M'], 0)
        self.assertEqual(pr.decode('cp15.sctlr', 0x00c5087a)['A'], 1)
        self.assertEqual(pr.decode('gicd.typer', 0xfc62)['lines'], 96)
        self.assertEqual(pr.decode('pmic.sys_ctl2', 0x2680), dict(long_press_reset_enable=1, reset_time_code=1))

    def test_snapshot_preserves_provenance(self):
        s = json.loads((pe.OUT / 'physical-handoff-snapshot.json').read_text())
        self.assertEqual(s['provenance']['capture_sha256'], pe.PINNED['capture_sha256'])
        self.assertEqual(s['counts'], dict(entries=662, repeat_samples=5, records=667))
        raw = {e['measurement']: e for e in s['entries']}
        self.assertEqual(raw['entry.r2']['raw'], '0x03800000')
        self.assertEqual(raw['entry.r2']['sample']['stage'], 'payload-entry')
        self.assertEqual(raw['cmu.devrst0']['sample']['stage'], 'stage-a')
        self.assertEqual(raw['i2c1.cmd']['sample']['stage'], 'stage-b-after-checkpoint-a-export')
        for e in s['entries']:
            if 'expected' in e:
                self.assertIn('provenance', e['expected'])
        self.assertIn('Not a complete or universal', s['scope'])

    def test_dtb_difference_is_exactly_the_strap_token_and_padding(self):
        phys = (RAW / 'ram-dtb.bin').read_bytes()
        rebuilt, det = pr.rebuild_dtb_without_token(phys)
        self.assertEqual(hashlib.sha256(rebuilt).hexdigest(),
                         '978a127dead4b161a2f87a534904bd9b0872071d03314533edcfeb7ac7c93628')
        self.assertEqual(det['removed_bytes'], 12)
        sem = fdt_tool.semantic_diff(fdt_tool.parse(rebuilt), fdt_tool.parse(phys))
        self.assertEqual([x['path'] for x in sem], ['/chosen:bootargs'])
        with self.assertRaises(ValueError):
            pr.rebuild_dtb_without_token(phys, token=b' notpresent=1')

    def test_bootcode_written_bytes_match_and_boot_code_is_two(self):
        bc = (RAW / 'ram-bootcode.bin').read_bytes()
        self.assertEqual(struct.unpack_from('<I', bc, 0)[0], 2)
        r = json.loads((pe.OUT / 'physical-memory-region-comparison.json').read_text())
        regs = {x['id']: x for x in r['regions']}
        self.assertTrue(regs['ram.bootcode']['offline_reconstruction']['equals_expected'])
        self.assertTrue(regs['ram.dtb']['offline_reconstruction']['equals_expected'])
        self.assertEqual(sorted(r['summary']['hash_matches']), ['ram.afi', 'ram.ini', 'ram.kinfo'])


class FdtToolTests(unittest.TestCase):
    def setUp(self):
        self.blob = (RAW / 'ram-dtb.bin').read_bytes()

    def test_physical_dtb_structure(self):
        f = fdt_tool.parse(self.blob)
        self.assertEqual(len(f.nodes), 203)
        self.assertEqual(fdt_tool.cells(f.nodes['/memory']['reg']), [0, 0x10000000])
        self.assertEqual(fdt_tool.validate(self.blob), [])
        self.assertIn('allenS500=1', fdt_tool.text(f.nodes['/chosen']['bootargs']))

    def test_cross_check_with_pr11_decoder(self):
        sys.path.insert(0, str(pe.DIAG))
        import capture_format as cf
        theirs = cf.parse_fdt(self.blob)
        mine = fdt_tool.parse(self.blob)
        self.assertEqual(sorted(theirs['nodes']), sorted(mine.nodes))
        for p, props in theirs['nodes'].items():
            self.assertEqual({k: bytes.fromhex(v) for k, v in props.items()}, mine.nodes[p])

    def test_malformed_blobs_are_rejected(self):
        with self.assertRaisesRegex(fdt_tool.FdtError, 'magic'):
            fdt_tool.parse(b'\0' * 64)
        with self.assertRaises(fdt_tool.FdtError):
            fdt_tool.parse(self.blob[:100])
        bad = bytearray(self.blob)
        struct.pack_into('>I', bad, 12, 0x7ff0)       # strings block beyond totalsize
        with self.assertRaises(fdt_tool.FdtError):
            fdt_tool.parse(bytes(bad))
        bad = bytearray(self.blob)
        h = fdt_tool.parse(self.blob).header
        struct.pack_into('>I', bad, h['off_dt_struct'], 7)  # invalid structure tag
        with self.assertRaisesRegex(fdt_tool.FdtError, 'tag'):
            fdt_tool.parse(bytes(bad))
        self.assertTrue(fdt_tool.validate(self.blob + b'\0'))  # length differs from totalsize

    def test_binary_diff_locates_blocks(self):
        b = bytearray(self.blob)
        b[-1] ^= 1
        d = fdt_tool.binary_diff(self.blob, bytes(b))
        self.assertEqual(d['differing_bytes'], 1)
        self.assertEqual(d['ranges'][0]['blocks'], ['free'])


def synthetic_zimage(inflated=0x00a00000, bss=0x00100000, size=0x00500000, text_offset=0x8000):
    z = bytearray(size)
    table = 0x100
    struct.pack_into('<6I', z, 0x24, ml.ZIMAGE_MAGIC, 0, size, 0x04030201, 0x45454545, table)
    piggy = size - 4
    struct.pack_into('<7I', z, table, 6, ml.ZIMAGE_TABLE_MAGIC, piggy, bss, text_offset, 0x10000, 0)
    struct.pack_into('<I', z, piggy, inflated)
    return bytes(z)


def uimage(payload, kind=2):
    hdr = bytearray(64)
    struct.pack_into('>7I', hdr, 0, ml.UIMAGE_MAGIC, 0, 0, len(payload), 0x8000, 0x8000, zlib.crc32(payload))
    return bytes(hdr) + payload


class MemoryLayoutTests(unittest.TestCase):
    def setUp(self):
        self.spec = ml.load_spec()
        self.dtb = None
        if HAVE_DTC:
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / 'x.dtb'
                rc, _ = dtc_check.compile_dts(dtc_check.DTS, out)
                self.assertEqual(rc, 0)
                self.dtb = out.read_bytes()

    def failed(self, res):
        return [r['check'] for r in res['checks'] if not r['passed']]

    def test_default_layout_passes_and_labels_estimates(self):
        res = ml.run(self.spec, dtb=self.dtb)
        self.assertEqual(self.failed(res), [])
        self.assertIn('inflated_size', res['estimates_used'])

    def test_real_artifact_sizes_are_read(self):
        z = synthetic_zimage(inflated=0x00800000, bss=0x00080000, size=0x00300000)
        info = ml.zimage_info(uimage(z))
        self.assertEqual((info['inflated_size'], info['kernel_bss_size'], info['malloc_size']), (0x800000, 0x80000, 0x10000))
        self.assertTrue(info['uimage_wrapped'])
        res = ml.run(self.spec, zimage=z, initrd=b'\0' * 0x1000, dtb=self.dtb)
        self.assertEqual(res['estimates_used'], [] if self.dtb else ['dtb_size'])
        self.assertEqual(res['result'], 'PASS')

    def test_kernel_overlapping_initrd_is_detected(self):
        res = ml.run(self.spec, zimage=synthetic_zimage(inflated=0x01f00000, bss=0x00200000, size=0x00800000))
        self.assertIn('C1-kernel-below-initrd', self.failed(res))
        self.assertIn('C2-workspace-below-initrd', self.failed(res))

    def test_initrd_overlapping_dtb_is_detected(self):
        res = ml.run(self.spec, initrd=b'\0' * 0x01900000)
        self.assertIn('C3-initrd-below-dtb', self.failed(res))
        self.assertIn('C9-no-overlap-per-phase', self.failed(res))

    def test_insufficient_decompression_space_is_detected(self):
        res = ml.run(self.spec, zimage=synthetic_zimage(inflated=0x01800000, bss=0x00100000, size=0x00800000))
        self.assertIn('C2-workspace-below-initrd', self.failed(res))

    def test_bad_text_offset_and_corrupt_zimage_are_rejected(self):
        with self.assertRaises(ml.LayoutError):
            ml.run(self.spec, zimage=synthetic_zimage(text_offset=0x10000))
        with self.assertRaises(ml.LayoutError):
            ml.zimage_info(b'\0' * 0x100)
        z = bytearray(synthetic_zimage())
        struct.pack_into('<I', z, 0x38, len(z) + 100)
        with self.assertRaises(ml.LayoutError):
            ml.zimage_info(bytes(z))

    def test_overflow_misalignment_and_coverage(self):
        spec = json.loads(json.dumps(self.spec))
        regions = {r['id']: r for r in spec['regions']}
        regions['top']['end'] = '0x100001000'
        regions['kinfo']['start'] = '0x0fb00800'
        res = ml.run(spec, dtb=self.dtb)
        f = self.failed(res)
        self.assertIn('C10-range:top', f)
        self.assertIn('C6-page-alignment:kinfo', f)
        if self.dtb:
            regions['kinfo']['start'] = '0x0fa00000'     # larger than the DTS reservation: not covered
            self.assertIn('C8-reservation-coverage:kinfo', self.failed(ml.run(spec, dtb=self.dtb)))

    def test_framebuffer_without_no_map_is_detected(self):
        if not self.dtb:
            self.skipTest('dtc not installed: reservation-coverage check needs a compiled DTB')
        blob = bytearray(self.dtb)
        f = fdt_tool.parse(bytes(blob))
        # rename the no-map property in the strings block so the framebuffer reservation loses it
        s0 = f.header['off_dt_strings']
        i = bytes(blob).find(b'no-map\0', s0)
        blob[i:i + 6] = b'no-mbp'
        res = ml.run(self.spec, dtb=bytes(blob))
        self.assertIn('C8-reservation-coverage:framebuffer', self.failed(res))

    def test_diagnostic_region_candidate_needs_a_reservation(self):
        res = ml.run(self.spec, dtb=self.dtb, with_diagnostic=True)
        if self.dtb:
            self.assertIn('C8-reservation-coverage:diag-marker', self.failed(res))
        self.assertNotIn('C9-no-overlap-per-phase', self.failed(res))


@unittest.skipUnless(HAVE_DTC, 'dtc not installed (device-tree-compiler): DTS compilation and DT policy checks skipped')
class DeviceTreeTests(unittest.TestCase):
    def compile_text(self, text):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'x.dts'
            shutil.copy(dtc_check.DTS.parent / 'atm7039s.dtsi', Path(td) / 'atm7039s.dtsi')
            src.write_text(text)
            rc, warn = dtc_check.compile_dts(src, Path(td) / 'x.dtb')
            self.assertEqual(rc, 0, warn)
            return (Path(td) / 'x.dtb').read_bytes()

    def check(self, text):
        policy = json.loads(dtc_check.POLICY.read_text())
        layout = json.loads(dtc_check.LAYOUT.read_text())
        return [r['check'] for r in dtc_check.check_blob(self.compile_text(text), policy, layout) if not r['passed']]

    def base(self):
        return dtc_check.DTS.read_text()

    def test_candidate_passes(self):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(dtc_check.main([]), 0)
        self.assertEqual(self.check(self.base()), [])

    def test_forbidden_compatible_is_detected(self):
        t = self.base().replace('\tchosen {', '\tl2: cache-controller@b0022000 {\n\t\tcompatible = "arm,pl310-cache";\n'
                                '\t\treg = <0xb0022000 0x1000>;\n\t};\n\n\tchosen {')
        f = self.check(t)
        self.assertIn('no forbidden compatible present', f)
        self.assertIn('every compatible is in the policy allowlist', f)
        self.assertIn('every device reg lies in a permitted MMIO block', f)

    def test_framebuffer_mismatch_is_detected(self):
        f = self.check(self.base().replace('stride = <2560>;', 'stride = <2048>;'))
        self.assertIn('simple-framebuffer matches the characterized framebuffer', f)
        f = self.check(self.base().replace('format = "a8r8g8b8";', 'format = "r5g6b5";'))
        self.assertIn('simple-framebuffer matches the characterized framebuffer', f)

    def test_missing_no_map_and_memory_name_are_detected(self):
        t = self.base().replace('\t\t\tno-map;\n', '', 1)
        self.assertIn('simple-framebuffer memory-region is a no-map reservation of the same range', self.check(t))
        t = self.base().replace('\tmemory {', '\tmemory@0 {')
        self.assertIn('U-Boot: a node named exactly /memory exists', self.check(t))

    def test_clock_controller_and_smp_properties_are_detected(self):
        t = self.base().replace('\tchosen {', '\tcmu: cmu@b0160000 { compatible = "actions,s500-cmu"; '
                                'reg = <0xb0160000 0x100>; #clock-cells = <1>; };\n\tchosen {')
        f = self.check(t)
        self.assertIn('no forbidden compatible present', f)
        t = self.base() + '\n&cpu0 { enable-method = "actions,s500-smp"; };\n'
        self.assertIn('no node uses enable-method', self.check(t))

    def test_bad_interrupt_is_detected(self):
        t = self.base()
        dtsi = (dtc_check.DTS.parent / 'atm7039s.dtsi').read_text().replace('<0 11 4>', '<0 99 4>')
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / 'atm7039s.dtsi').write_text(dtsi)
            (Path(td) / 'x.dts').write_text(t)
            rc, _ = dtc_check.compile_dts(Path(td) / 'x.dts', Path(td) / 'x.dtb')
            blob = (Path(td) / 'x.dtb').read_bytes()
        policy = json.loads(dtc_check.POLICY.read_text())
        layout = json.loads(dtc_check.LAYOUT.read_text())
        f = [r['check'] for r in dtc_check.check_blob(blob, policy, layout) if not r['passed']]
        self.assertIn('interrupt specifiers resolve to valid GIC lines', f)


class KconfigTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(kc.POLICY.read_text())
        self.fragment = kc.parse_config(kc.FRAGMENT.read_text())

    def resolved_good(self):
        r = {k: v for k, v in self.fragment.items()}
        for k in self.policy['required_y']:
            r.setdefault(k, 'y')
        return r

    def test_parse_config(self):
        c = kc.parse_config('CONFIG_A=y\n# CONFIG_B is not set\nCONFIG_C="x"\nnoise\n')
        self.assertEqual(c, dict(A='y', B='n', C='"x"'))

    def test_good_configuration_passes(self):
        rows, _ = kc.check(self.resolved_good(), self.fragment, self.policy)
        self.assertEqual([r['check'] for r in rows if not r['passed']], [])

    def test_forbidden_symbol_is_detected(self):
        r = self.resolved_good()
        r['SMP'] = 'y'
        r['CLK_OWL_S500'] = 'y'
        rows, _ = kc.check(r, self.fragment, self.policy)
        bad = {x['check']: x['detail'] for x in rows if not x['passed']}
        self.assertIn('no forbidden symbol is y', bad)
        self.assertIn('SMP', bad['no forbidden symbol is y'])

    def test_unhonoured_or_unknown_symbol_is_detected(self):
        frag = dict(self.fragment, NOT_A_SYMBOL='y')
        rows, _ = kc.check(self.resolved_good(), frag, self.policy)
        self.assertIn('every fragment assignment is honoured', [x['check'] for x in rows if not x['passed']])

    def test_unreviewed_hardware_symbol_is_detected(self):
        r = self.resolved_good()
        r['SERIAL_8250'] = 'y'                       # not requested, hardware-facing, not reviewed
        rows, auto = kc.check(r, self.fragment, self.policy, baseline={})
        self.assertIn('SERIAL_8250', auto)
        self.assertIn('automatically enabled hardware-facing symbols are reviewed', [x['check'] for x in rows if not x['passed']])

    def test_fragment_and_policy_agree(self):
        for k, v in self.fragment.items():
            if v == 'y':
                self.assertNotIn(k, self.policy['forbidden_y'], k)
        for k in self.policy['required_y']:
            self.assertNotEqual(self.fragment.get(k), 'n', k)

    @unittest.skipUnless(Path(__import__('os').environ.get('ATM7039S_LINUX_SRC', '/nonexistent')).is_dir(),
                         'set ATM7039S_LINUX_SRC to a v6.12 checkout to resolve the fragment with the real Kconfig')
    def test_resolve_with_real_kconfig(self):
        import contextlib
        import io
        import os
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(kc.main(['resolve', '--linux-src', os.environ['ATM7039S_LINUX_SRC']]), 0)


class SpecificationConsistencyTests(unittest.TestCase):
    def test_framebuffer_is_consistent_everywhere(self):
        policy = json.loads(dtc_check.POLICY.read_text())['framebuffer']
        layout = {r['id']: r for r in json.loads(dtc_check.LAYOUT.read_text())['regions']}
        fb = layout['framebuffer']
        self.assertEqual(int(policy['base'], 16), int(fb['start'], 16))
        self.assertEqual(int(policy['base'], 16) + int(policy['size'], 16), int(fb['end'], 16))
        self.assertEqual(policy['stride'] * policy['height'], int(policy['size'], 16))
        self.assertEqual(int(fb['end'], 16), 0x0fd2c000)
        snap = json.loads((pe.OUT / 'physical-handoff-snapshot.json').read_text())
        de = {e['measurement']: e for e in snap['entries']}
        self.assertEqual(int(de['de.r0430']['raw'], 16), int(policy['base'], 16))

    def test_uenv_matches_contract(self):
        contract = json.loads((ROOT / 'specifications' / 'linux-bringup-contract.json').read_text())
        uenv = (ROOT / 'linux' / 'boot' / 'uEnv.txt').read_text()
        line = [x for x in uenv.splitlines() if x.startswith('bootargs=')][0][len('bootargs='):]
        self.assertEqual(line, contract['command_line']['uenv_bootargs'])
        for t in contract['uboot_acceptance']['required_bootargs']:
            self.assertIn(t, line.split())

    def test_referenced_files_exist(self):
        for name in ('linux-bringup-contract', 'linux-memory-layout', 'linux-hardware-access-policy',
                     'linux-boot-checkpoints', 'linux-bringup-readiness'):
            text = (ROOT / 'specifications' / f'{name}.json').read_text()
            for ref in set(__import__('re').findall(r'(?:tools|specifications|evidence|linux|reports)/[A-Za-z0-9_./-]+\.(?:py|json|dts|dtsi|config|txt|md)', text)):
                self.assertTrue((ROOT / ref).exists(), f'{name}: {ref}')

    def test_firmware_attribution_supports_acceptance_claim(self):
        a = json.loads((pe.OUT / 'firmware-attribution.json').read_text())
        self.assertTrue(a['baseline']['reproduces_committed_expected_dtb'])
        self.assertEqual(a['candidate']['result'], 'ACCEPTED')
        self.assertTrue(all(c['passed'] for c in a['candidate']['checks']))
        self.assertEqual(a['i2c_and_gpio_model_state_at_I']['i2c_device_model']['0x18'], '0x8f35')
        self.assertIn('EMULATED', a['classification'])


class TimerWrapTests(unittest.TestCase):
    def test_multiple_wraps(self):
        e = tw.Extender(bits=32)
        t = 0
        step = 0x9000_0000          # < one period: three samples cross wraps
        e.sample(0xffff_fff0)
        for k in range(1, 8):
            t += step
            self.assertEqual(e.sample((0xffff_fff0 + t) & 0xffffffff), t)
        self.assertGreater(e.total, 3 << 32)

    def test_small_counter_width(self):
        e = tw.Extender(bits=8)
        vals = [250, 3, 200, 100, 50]
        out = [e.sample(v) for v in vals]
        self.assertEqual(out, [0, 9, 206, 362, 568])

    def test_stopped_counter_is_detected(self):
        e = tw.Extender(stopped_after=3)
        for _ in range(4):
            e.sample(1234)
        self.assertTrue(e.stopped)
        e.sample(1300)
        self.assertFalse(e.stopped)

    def test_invalid_inputs(self):
        with self.assertRaises(tw.CounterError):
            tw.Extender(bits=32).sample(1 << 32)
        with self.assertRaises(tw.CounterError):
            tw.Extender(bits=0)
        with self.assertRaises(tw.CounterError):
            tw.interval(-1, 5)
        with self.assertRaises(tw.CounterError):
            tw.Extender().seconds(0)

    def test_interval_and_period(self):
        self.assertEqual(tw.interval(0xfffffff0, 0x10), 0x20)
        self.assertAlmostEqual(tw.wrap_period_seconds(24_000_000), 178.957, places=2)
        self.assertAlmostEqual(tw.max_sampling_gap_seconds(24_000_000, margin=0.5), 89.478, places=2)
        e = tw.Extender()
        e.sample(0)
        e.sample(24_000_000)
        self.assertEqual(e.seconds(24_000_000)['basis'], 'nominal frequency (estimate)')
        self.assertEqual(e.seconds(24_000_000, measured=True)['basis'], 'measured frequency')


if __name__ == '__main__':
    unittest.main()
