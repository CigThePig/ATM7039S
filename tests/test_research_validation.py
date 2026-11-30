"""Tiered validation planning, dependency mapping and resumable campaigns (no firmware)."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import validate_research as vr

SPEC = vr.load_spec()


def args(level, **kw):
    base = dict(level=level, component=None, base='HEAD', release=None, family=None, medium=None, capacity=None,
                scenario=None, group=None, experiment=None, through=None)
    base.update(kw)
    return argparse.Namespace(**base)


class Specification(unittest.TestCase):
    def test_components_reference_existing_tests_sets_and_components(self):
        tests = {p.stem for p in (vr.ROOT / 'tests').glob('test_*.py')}
        for name, comp in SPEC['components'].items():
            with self.subTest(component=name):
                for test in comp['tests']:
                    self.assertIn(test.removeprefix('tests.'), tests)
                for ref in comp['experiments']:
                    self.assertIn(ref, SPEC['experiment_sets'])
                for down in comp['downstream']:
                    self.assertIn(down, SPEC['components'])
                self.assertIn(comp['impact'], SPEC['impact_requires'])
        for test in SPEC['quick_tests']:
            self.assertIn(test.removeprefix('tests.'), tests)

    def test_every_symbol_of_the_executor_modules_is_claimed(self):
        """A new top-level symbol must be assigned to a component (or it escalates affected validation)."""
        for path in ('tools/uboot_relocation.py', 'tools/uboot_runtime_models.py'):
            symbols = vr.symbol_table((vr.ROOT / path).read_text())
            claims = [pat for comp in SPEC['components'].values() for pat in comp['symbols'].get(path, ())]
            unclaimed = sorted(s for s in symbols if s not in ('<docstring>', '<statement>') and
                               not any(vr.fnmatch(s, pat) for pat in claims))
            with self.subTest(path=path):
                self.assertEqual(unclaimed, [])

    def test_every_tool_and_tracked_path_is_claimed(self):
        tracked = vr.git('ls-files').stdout.splitlines()
        unclaimed = []
        for path in tracked:
            if path.startswith('tests/') or path in {c for comp in SPEC['components'].values() for c in comp['symbols']}:
                continue
            if not any(vr.fnmatch(path, pat) for comp in SPEC['components'].values() for pat in comp['paths']):
                unclaimed.append(path)
        # Unclaimed tracked files escalate to full verification; keep the list empty for tools/ and specifications/.
        self.assertEqual([p for p in unclaimed if p.startswith(('tools/', 'specifications/'))], [])


class SymbolDiff(unittest.TestCase):
    OLD = 'import a\nX = 1\n\ndef f():\n    return 1\n\nclass C:\n    def m(self):\n        return 2\n    def n(self):\n        return 3\n'

    def test_only_changed_symbols_are_reported(self):
        new = self.OLD.replace('return 2', 'return 5')
        self.assertEqual(vr.changed_symbols(self.OLD, new), ['C.m'])
        self.assertEqual(vr.changed_symbols(self.OLD, self.OLD.replace('X = 1', 'X = 2')), ['X'])
        self.assertEqual(vr.changed_symbols(self.OLD, self.OLD.replace('import a', 'import b')), ['<imports>'])
        self.assertEqual(vr.changed_symbols(self.OLD, self.OLD + '\ndef g():\n    pass\n'), ['g'])

    def test_comment_and_formatting_changes_select_nothing(self):
        self.assertEqual(vr.changed_symbols(self.OLD, self.OLD.replace('X = 1', 'X = (1)  # same')), [])

    def test_missing_or_unparsable_sources_are_unknown(self):
        self.assertIsNone(vr.changed_symbols(None, self.OLD))
        self.assertIsNone(vr.changed_symbols(self.OLD, 'def ('))


class Classification(unittest.TestCase):
    def classify(self, path, old, new):
        return vr.classify_changes(SPEC, [path], read_old=lambda p: old, read_new=lambda p: new)

    def test_documentation_change_selects_no_experiment(self):
        comps, _, unclaimed = vr.classify_changes(SPEC, ['reports/uboot-relocation-reconstruction.md'],
                                                  read_old=lambda p: '', read_new=lambda p: '')
        self.assertEqual((comps, unclaimed), ({'documentation'}, []))

    def test_continuation_change_does_not_select_the_reference_matrix(self):
        src = (vr.ROOT / 'tools/uboot_relocation.py').read_text()
        new = src.replace('"""Remove the continuation guard and reseal.', '"""Remove the guard and reseal.')
        comps, reasons, unclaimed = self.classify('tools/uboot_relocation.py', src, new)
        self.assertEqual((comps, unclaimed), ({'continuation-policy'}, []))
        p = vr.plan(args('affected'), SPEC) if False else None
        closed = vr.closure(SPEC, comps)
        sets = {s for c in closed for s in SPEC['components'][c]['experiments']}
        self.assertNotIn('relocation-all', sets)

    def test_execution_change_selects_the_full_relocation_matrix(self):
        src = (vr.ROOT / 'tools/uboot_relocation.py').read_text()
        new = src.replace("self.blocks += 1\n        self.bytes += size", "self.blocks += 1\n        self.bytes += size  ", 1)
        new = src.replace('BUDGET = 40_000_000', 'BUDGET = 40_000_001')
        comps, _, unclaimed = self.classify('tools/uboot_relocation.py', src, new)
        self.assertIn('relocation-execution', comps)
        sets = {s for c in vr.closure(SPEC, comps) for s in SPEC['components'][c]['experiments']}
        self.assertIn('relocation-all', sets)

    def test_unclaimed_symbol_or_file_is_reported(self):
        src = (vr.ROOT / 'tools/uboot_relocation.py').read_text()
        comps, _, unclaimed = self.classify('tools/uboot_relocation.py', src, src + '\nNEW_THING = 1\n')
        self.assertEqual(unclaimed, ['tools/uboot_relocation.py:NEW_THING'])
        comps, _, unclaimed = vr.classify_changes(SPEC, ['tools/brand_new_tool.py'], read_old=lambda p: None,
                                                  read_new=lambda p: '')
        self.assertEqual(unclaimed, ['tools/brand_new_tool.py'])


class Planning(unittest.TestCase):
    def test_quick_never_requires_firmware(self):
        p = vr.plan(args('quick'), SPEC)
        self.assertFalse(p['firmware_required'])
        self.assertEqual(p['experiments'], [])
        for slow in SPEC['quick_excluded']:
            self.assertNotIn(slow, p['tests'])

    def test_smoke_covers_both_families_and_both_media(self):
        p = vr.plan(args('smoke'), SPEC)
        ids = [r['id'] for r in p['experiments']]
        self.assertEqual(len(ids), 4)
        releases = {r['release'] for r in p['experiments']}
        self.assertTrue(releases & set(vr.FAMILIES['december']) and releases & set(vr.FAMILIES['march']))
        self.assertTrue(any('sd0-' in i for i in ids) and any('sd2-' in i for i in ids))

    def test_explicit_selection_by_family_medium_and_checkpoint(self):
        p = vr.plan(args('targeted', family=['december'], medium=['sd0'], through='relocated-bss-cleared'), SPEC)
        self.assertEqual([r['id'] for r in p['experiments']],
                         ['stock-221203/sd0-reference@relocated-bss-cleared',
                          'stock-221223/sd0-reference@relocated-bss-cleared'])
        p = vr.plan(args('targeted', release=['koriki-v1.0'], group=['relocation-controls']), SPEC)
        self.assertEqual(len(p['experiments']), 16)
        p = vr.plan(args('targeted', capacity=['128m']), SPEC)
        self.assertEqual(len(p['experiments']), 4)

    def test_a_requested_checkpoint_at_or_after_the_scenario_stop_is_the_full_experiment(self):
        p = vr.plan(args('targeted', experiment=['koriki-v1.0/relocation-overlap@command-loop-entry']), SPEC)
        self.assertEqual(p['experiments'][0]['id'], 'koriki-v1.0/relocation-overlap')

    def test_full_plan_is_the_complete_matrix_with_obligations(self):
        p = vr.plan(args('full'), SPEC)
        self.assertEqual(len(p['experiments']), 51)
        self.assertTrue(all(r['through'] is None for r in p['experiments']))
        self.assertEqual(p['tests'], ['discover'])
        self.assertEqual(len(p['historical']), len(SPEC['historical_obligations']))

    def test_prefix_variants_collapse_into_the_full_run(self):
        p = vr.plan(args('targeted', component=['continuation-policy', 'relocation-execution']), SPEC)
        ids = [r['id'] for r in p['experiments']]
        self.assertIn('koriki-v1.0/sd2-reference', ids)
        self.assertNotIn('koriki-v1.0/sd2-reference@relocated-bss-cleared', ids)

    def test_longest_first_order_and_estimates(self):
        p = vr.plan(args('smoke'), SPEC)
        estimates = [r['estimate_seconds'] for r in p['experiments']]
        self.assertEqual(estimates, sorted(estimates, reverse=True))

    def test_auto_jobs_respects_memory_and_quota(self):
        self.assertEqual(vr.auto_jobs(dict(cpus=8, cpu_quota=2, mem_available_mib=64000), 10), 2)
        self.assertEqual(vr.auto_jobs(dict(cpus=8, cpu_quota=None, mem_available_mib=1024 + 2 * vr.WORKER_MIB), 10), 2)
        self.assertEqual(vr.auto_jobs(dict(cpus=8, cpu_quota=None, mem_available_mib=None), 3), 3)


class CampaignJournal(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.identity = dict(fingerprint='f' * 64, manifests={'a/b': '1'}, full=False)

    def test_completed_results_are_reused_only_by_an_identical_campaign(self):
        c = vr.Campaign(self.dir, self.identity)
        self.assertEqual(c.load('a/b'), (None, 'unstarted'))
        c.start('a/b')
        self.assertEqual(c.load('a/b'), (None, 'interrupted'))
        c.finish('a/b', dict(status='reproduced'))
        row, state = c.load('a/b')
        self.assertEqual((row['status'], row['invocation'], state), ('reproduced', 0, 'completed'))
        c.log(dict(invocation=0))
        again = vr.Campaign(self.dir, self.identity, resume=True)
        self.assertEqual(again.invocation, 1)
        with self.assertRaises(SystemExit):
            vr.Campaign(self.dir, self.identity)                    # no silent reuse without --resume
        with self.assertRaises(SystemExit):
            vr.Campaign(self.dir, dict(self.identity, fingerprint='e' * 64), resume=True)

    def test_partial_or_foreign_result_files_are_never_admitted(self):
        c = vr.Campaign(self.dir, self.identity)
        path = c.results_dir / f"{c._name('a/b')}.json"
        path.write_text('{"status": "repro')                       # truncated
        self.assertEqual(c.load('a/b'), (None, 'rejected-corrupt'))
        path.write_text(json.dumps(dict(status='reproduced', campaign='0' * 64, experiment='a/b')))
        self.assertEqual(c.load('a/b'), (None, 'rejected-identity'))

    def test_run_experiments_reuses_and_labels_provenance(self):
        c = vr.Campaign(self.dir, self.identity)
        c.finish('a/b', dict(status='reproduced', wall_seconds=1.0))
        rows = [dict(id='a/b', release='a', scenario='b', through=None)]
        records, status = vr.run_experiments(rows, 'FW', 1, c, out=open('/dev/null', 'w'))
        self.assertEqual(status, {'a/b': 'reused'})
        self.assertIn('reused, not re-executed', records['a/b']['provenance'])


if __name__ == '__main__':
    unittest.main()
