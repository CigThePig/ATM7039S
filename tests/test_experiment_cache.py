"""Experiment cache identity, admission and bypass (synthetic fixtures; no firmware).

The last test runs the real build() over the 51-experiment matrix with the
executor replaced by a deterministic stub, serially and with two workers, to
show worker configuration cannot change the evidence bytes.
"""
from dataclasses import asdict
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import experiment_cache as cache


def manifest(**changes):
    base = dict(cache_schema=cache.SCHEMA, evidence_format=2, checkpoint_format=2, trace_format=2,
                release='koriki-v1.0', expanded_sha256='a' * 64, scenario=dict(name='sd2-reference', budget=40,
                                                                             through='command-loop-entry'),
                hypotheses='h' * 64, dependencies=dict(unicorn='2.1.4', capstone='5.0.6', python='3.13'),
                implementation='i' * 64)
    base.update(changes)
    return base


RESULT = dict(scenario=dict(name='sd2-reference'), terminal=dict(outcome='command-loop-entry'),
              classification='continuous reference under modeled hardware')


def altered(data):
    entry = json.loads(data)
    entry['result']['terminal']['outcome'] = 'relocated-bss-cleared'    # digest left unchanged
    return cache.canonical(entry)


class Admission(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.dir.iterdir()])

    def stored(self, m=None):
        c = cache.Cache(self.dir, 'write')
        c.store(m or manifest(), RESULT)
        return cache.Cache(self.dir, 'resume')

    def test_valid_entry_is_reused(self):
        c = self.stored()
        self.assertEqual(c.load(manifest()), RESULT)
        self.assertEqual(c.stats['hit'], 1)

    def test_any_changed_input_misses(self):
        c = self.stored()
        changes = dict(implementation='j' * 64, expanded_sha256='b' * 64,
                       scenario=dict(name='sd2-reference', budget=41, through='command-loop-entry'),
                       hypotheses='g' * 64, evidence_format=3,
                       dependencies=dict(unicorn='2.1.3', capstone='5.0.6', python='3.13'))
        for key, value in changes.items():
            with self.subTest(field=key):
                self.assertIsNone(c.load(manifest(**{key: value})))
        stop = manifest(scenario=dict(name='sd2-reference', budget=40, through='relocated-bss-cleared'))
        self.assertIsNone(c.load(stop))
        self.assertEqual(c.stats['miss'], len(changes) + 1)

    def test_entry_whose_manifest_differs_from_its_key_is_rejected(self):
        self.stored()
        path = next(self.dir.glob('*.json'))
        entry = json.loads(path.read_bytes())
        entry['manifest']['implementation'] = 'k' * 64
        path.write_bytes(cache.canonical(entry))
        c = cache.Cache(self.dir, 'resume')
        self.assertIsNone(c.load(manifest()))
        self.assertEqual(c.stats['rejected-identity-mismatch'], 1)

    def test_malformed_truncated_and_altered_entries_are_rejected(self):
        for damage, reason in ((lambda b: b[:len(b) // 2], 'corrupt-or-truncated'),
                               (lambda b: b'not json', 'corrupt-or-truncated'),
                               (altered, 'result-digest-mismatch'),
                               (lambda b: b.replace(b'"cache_schema":2', b'"cache_schema":1'), 'incompatible-schema')):
            with self.subTest(reason=reason):
                self.stored()
                path = next(self.dir.glob('*.json'))
                path.write_bytes(damage(path.read_bytes()))
                c = cache.Cache(self.dir, 'resume')
                self.assertIsNone(c.load(manifest()))
                self.assertEqual(c.stats[f'rejected-{reason}'], 1)
                path.unlink()

    def test_result_structure_is_validated(self):
        c = cache.Cache(self.dir, 'write')
        c.store(manifest(), dict(RESULT, scenario=dict(name='other')))
        c = cache.Cache(self.dir, 'resume')
        self.assertIsNone(c.load(manifest(), lambda r: r['scenario'] == dict(name='sd2-reference')))
        self.assertEqual(c.stats['rejected-result-structure'], 1)

    def test_legacy_entries_are_never_read(self):
        (self.dir / 'koriki-v1.0__sd2-reference.json').write_bytes(json.dumps(RESULT).encode())
        c = cache.Cache(self.dir, 'resume')
        self.assertIsNone(c.load(manifest()))
        self.assertEqual((c.stats['rejected-legacy-unidentified'], c.stats['miss']), (1, 1))

    def test_interrupted_write_leaves_no_admissible_entry(self):
        key = cache.Cache.key(manifest())
        (self.dir / f'.{key}.json.123.tmp').write_bytes(b'{"cache_schema":2,"key":"' + key.encode())
        c = cache.Cache(self.dir, 'resume')
        self.assertIsNone(c.load(manifest()))
        self.assertEqual(c.stats['miss'], 1)

    def test_write_and_off_modes_never_read(self):
        self.stored()
        for mode in ('write', 'off'):
            c = cache.Cache(self.dir if mode == 'write' else None, mode)
            self.assertIsNone(c.load(manifest()))
            self.assertEqual(c.stats['not-read'], 1)


class Fingerprint(unittest.TestCase):
    def test_uncommitted_source_edits_change_the_fingerprint_and_unrelated_files_do_not(self):
        root = Path(tempfile.mkdtemp())
        (root / 'entry.py').write_text('import helper\nfrom other import x\n')
        (root / 'helper.py').write_text('VALUE = 1\n')
        (root / 'other.py').write_text('def f():\n    import late\n')
        (root / 'late.py').write_text('')
        (root / 'unrelated.py').write_text('')
        (root / 'README.md').write_text('docs')
        first = cache.implementation_fingerprint('entry', root)
        self.assertEqual(sorted(first['files']), ['entry.py', 'helper.py', 'late.py', 'other.py'])
        (root / 'unrelated.py').write_text('changed')
        (root / 'README.md').write_text('changed docs')
        self.assertEqual(cache.implementation_fingerprint('entry', root)['sha256'], first['sha256'])
        (root / 'late.py').write_text('# edited, not committed\n')
        self.assertNotEqual(cache.implementation_fingerprint('entry', root)['sha256'], first['sha256'])

    def test_real_manifest_binds_the_experiment_inputs(self):
        import uboot_relocation as reloc
        a = reloc.experiment_manifest('koriki-v1.0', 'sd2-reference')
        b = reloc.experiment_manifest('stock-221203', 'sd2-reference')
        c = reloc.experiment_manifest('koriki-v1.0', 'instruction-budget')
        self.assertNotEqual(a['expanded_sha256'], b['expanded_sha256'])
        self.assertNotEqual(a['scenario'], c['scenario'])
        for field in ('implementation', 'startup_evidence_sha256', 'hypotheses', 'dependencies', 'source_pins'):
            self.assertIn(field, a)
        self.assertEqual(a['scenario']['through'], reloc.CHECKPOINTS[-1])


class Build(unittest.TestCase):
    def fake_observe(self, directory, release, name, detail=False, identity=None):
        import uboot_relocation as reloc
        if identity is not None:
            identity['verified_expanded_sha256'] = 'stub'
        return dict(scenario=asdict(reloc.SCENARIOS[name]), classification=reloc.SCENARIOS[name].classification,
                    terminal=dict(outcome='stub', release=release))

    def test_serial_and_parallel_builds_are_byte_identical_and_report_cache_use(self):
        import uboot_relocation as reloc
        with mock.patch.object(reloc, 'observe', self.fake_observe):
            serial_report, parallel_report = {}, {}
            serial = reloc.evidence_bytes(reloc.build('FW', jobs=1, report=serial_report))
            parallel = reloc.evidence_bytes(reloc.build('FW', jobs=2, report=parallel_report))
            self.assertEqual(serial, parallel)
            self.assertEqual(serial_report['stats'], dict(executed=51))
            self.assertEqual(len(json.loads(serial)['matrix']['historical']), 50)
            directory = tempfile.mkdtemp()
            write, resume = {}, {}
            reloc.build('FW', jobs=1, cache_dir=directory, cache_mode='write', report=write)
            again = reloc.evidence_bytes(reloc.build('FW', jobs=1, cache_dir=directory, cache_mode='resume',
                                                     report=resume))
            self.assertEqual(again, serial)
            self.assertEqual(write['stats'], dict(executed=51, stored=51))
            self.assertEqual(resume['stats'], dict(hit=51))

    def test_harness_errors_are_never_written_as_evidence(self):
        import uboot_relocation as reloc

        def broken(directory, release, name, detail=False, identity=None):
            row = self.fake_observe(directory, release, name)
            row['terminal'] = dict(outcome='harness-internal-error', detail='TypeError')
            return row
        with mock.patch.object(reloc, 'observe', broken):
            with self.assertRaisesRegex(RuntimeError, 'harness defects'):
                reloc.build('FW', jobs=1)


if __name__ == '__main__':
    unittest.main()
