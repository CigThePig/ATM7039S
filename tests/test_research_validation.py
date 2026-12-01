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

    def test_the_cgroup_memory_allowance_bounds_workers(self):
        """Review finding: a container's memory.max bounds concurrency even when host memory is ample."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'memory.max').write_text(str(2 * 1024 ** 3) + '\n')
            (root / 'memory.current').write_text(str(512 * 1024 ** 2) + '\n')
            self.assertEqual(vr.cgroup_memory_available_mib(root), 1536)
            (root / 'memory.max').write_text('max\n')
            self.assertIsNone(vr.cgroup_memory_available_mib(root))
        res = dict(cpus=8, cpu_quota=None, mem_available_mib=1536, worker_peak_mib_estimate=vr.WORKER_MIB)
        self.assertEqual(vr.auto_jobs(res, 51), 1)                     # (1536 - 1024) // 450

    def test_auto_jobs_respects_memory_and_quota(self):
        self.assertEqual(vr.auto_jobs(dict(cpus=8, cpu_quota=2, mem_available_mib=64000), 10), 2)
        self.assertEqual(vr.auto_jobs(dict(cpus=8, cpu_quota=None, mem_available_mib=1024 + 2 * vr.WORKER_MIB), 10), 2)
        self.assertEqual(vr.auto_jobs(dict(cpus=8, cpu_quota=None, mem_available_mib=None), 3), 3)


class CampaignJournal(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.identity = dict(fingerprint='f' * 64, manifests={'a/b': '1'}, full=False, expected_evidence_sha256='a' * 64)

    def test_completed_results_are_reused_only_by_an_identical_campaign(self):
        c = vr.Campaign(self.dir, self.identity)
        self.assertEqual(c.load('a/b'), (None, 'unstarted'))
        c.start('a/b')
        self.assertEqual(c.load('a/b'), (None, 'interrupted'))
        c.finish('a/b', dict(status='reproduced', compared_against='a' * 64))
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
        c.finish('a/b', dict(status='reproduced', wall_seconds=1.0, compared_against='a' * 64))
        rows = [dict(id='a/b', release='a', scenario='b', through=None)]
        records, status = vr.run_experiments(rows, 'FW', 1, c, out=open('/dev/null', 'w'))
        self.assertEqual(status, {'a/b': 'reused'})
        self.assertIn('reused, not re-executed', records['a/b']['provenance'])

    def test_a_verdict_compared_against_other_evidence_is_rejected_and_re_executed(self):
        """Review issue 2: a stored verdict is reused only against the committed evidence it was compared with."""
        c = vr.Campaign(self.dir, self.identity)
        c.finish('a/b', dict(status='reproduced', compared_against='b' * 64))      # compared with other evidence
        self.assertEqual(c.load('a/b'), (None, 'rejected-stale-comparison'))
        c.finish('a/b', dict(status='reproduced'))                                  # no binding recorded at all
        self.assertEqual(c.load('a/b'), (None, 'rejected-stale-comparison'))
        calls = []

        def fake(task):
            calls.append(task)
            return task[1]['id'], dict(status='mismatch', compared_against=task[3], wall_seconds=0.1)
        original, vr._run_experiment = vr._run_experiment, fake
        try:
            records, status = vr.run_experiments([dict(id='a/b', release='a', scenario='b', through=None)], 'FW', 1,
                                                 c, out=open('/dev/null', 'w'))
        finally:
            vr._run_experiment = original
        self.assertEqual((status, records['a/b']['status'], len(calls)), ({'a/b': 'executed'}, 'mismatch', 1))
        self.assertEqual(calls[0][3], 'a' * 64)                     # the worker is told which evidence to expect
        self.assertEqual(c.rejected, {'a/b': 'rejected-stale-comparison'})

    def test_changed_committed_evidence_changes_the_campaign_identity(self):
        vr.Campaign(self.dir, self.identity)
        with self.assertRaises(SystemExit):
            vr.Campaign(self.dir, dict(self.identity, expected_evidence_sha256='c' * 64), resume=True)

    def test_the_planned_identity_includes_the_committed_evidence_digest(self):
        import hashlib
        import uboot_relocation as reloc
        self.assertEqual(vr.committed_evidence_sha256(), hashlib.sha256(reloc.EVIDENCE.read_bytes()).hexdigest())


class TestLoading(unittest.TestCase):
    def test_discover_and_module_modes_load_the_same_test_ids(self):
        """The full level's discover mode (regression: it failed to load because tests/ is not a package)."""
        discovered = vr._ids(vr.load_suite(['discover']))
        self.assertGreater(len(discovered), 700)
        self.assertFalse([i for i in discovered if 'FailedTest' in i or i.startswith('unittest.')])
        module = vr._ids(vr.load_suite(['tests.test_unified_boot_chain']))
        self.assertTrue(module and module <= discovered)
        for ob in SPEC['historical_obligations']:
            for name in ob.get('tests', ()):
                self.assertIn(name, discovered)


class ChildRunner(unittest.TestCase):
    def test_the_child_reports_per_test_outcomes_after_running(self):
        """End to end through the subprocess (regression: ids were collected after unittest released the tests)."""
        result = vr.run_tests(['tests.test_kallsyms'])
        self.assertEqual(result['returncode'], 0, result.get('tail') or result.get('error'))
        self.assertEqual((result['failures'], result['errors']), (0, 0))
        self.assertEqual(len(result['executed_ids']) + len(result['skipped_ids']), result['run'])
        self.assertTrue(all(i.startswith('tests.test_kallsyms.') for i in result['executed_ids']))

    def test_firmware_free_runs_suppress_the_loader_input(self):
        """Review finding: quick/smoke tests must not pick up ATM7039S_STOCK_LOADERS from the environment."""
        from unittest import mock
        seen = []

        def fake(cmd, cwd=None, env=None, capture_output=None, text=None):
            seen.append(dict(env))
            return mock.Mock(stdout='{"unittest": {"run": 0}}', stderr='', returncode=0)
        with mock.patch.dict(vr.os.environ, {'ATM7039S_STOCK_LOADERS': '/loaders', 'ATM_FIRMWARE_DIR': '/fw'}), \
                mock.patch.object(vr.subprocess, 'run', fake):
            vr.run_tests(['tests.test_ddr_timing'])
            vr.run_tests(['tests.test_ddr_timing'], firmware='/fw')
            vr.run_tests(['tests.test_ddr_timing'], env_extra={'ATM7039S_STOCK_LOADERS': '/explicit'})
        self.assertNotIn('ATM7039S_STOCK_LOADERS', seen[0])
        self.assertNotIn('ATM_FIRMWARE_DIR', seen[0])
        self.assertEqual((seen[1]['ATM7039S_STOCK_LOADERS'], seen[1]['ATM_FIRMWARE_DIR']), ('/loaders', '/fw'))
        self.assertEqual(seen[2]['ATM7039S_STOCK_LOADERS'], '/explicit')

    def test_a_class_level_skip_never_counts_as_execution(self):
        """Review finding: setUpClass raising SkipTest is reported against a placeholder, never against the class's
        tests. They must not appear as executed, so the dram-complete-loaders obligation stays outstanding."""
        import tempfile
        with tempfile.TemporaryDirectory() as empty:
            result = vr.run_tests(['tests.test_dram_complete'], env_extra={'ATM7039S_STOCK_LOADERS': empty})
        self.assertEqual(result['returncode'], 0, result.get('tail') or result.get('error'))
        firmware = [i for i in result['executed_ids'] if '.TestFirmwareBacked.' in i]
        self.assertEqual(firmware, [])
        p = vr.plan(args('full'), SPEC)
        rows, _ = vr.completion(p, SPEC, result, campaign_complete=True)
        self.assertEqual({r['id']: r['status'] for r in rows}['dram-complete-loaders'], 'outstanding')


class Completion(unittest.TestCase):
    """Review issue 3: 'all executed checks passed' is distinguished from 'all required checks completed'."""

    def plan(self):
        return vr.plan(args('full'), SPEC)

    def report(self, executed=(), skipped=(), failed=()):
        return dict(tests=dict(executed_ids=list(executed), skipped_ids=[list(x) for x in skipped],
                               failed_ids=list(failed)))

    def test_obligations_complete_only_when_every_named_test_executed_and_passed(self):
        p = self.plan()
        by_id = {ob['id']: ob for ob in p['historical']}
        dram = by_id['pr9-sd2-dram-520']['tests'][0]
        rows, outstanding = vr.completion(p, SPEC, self.report(executed=[dram]), campaign_complete=True)
        status = {r['id']: r['status'] for r in rows}
        self.assertEqual(status['pr9-sd2-dram-520'], 'completed')
        self.assertEqual(status['runtime-source-pins'], 'outstanding')          # command-only: never assumed
        self.assertIn('ddr-timing', {o['id'] for o in outstanding})
        rows, _ = vr.completion(p, SPEC, self.report(executed=[dram], failed=[dram]), campaign_complete=True)
        self.assertEqual({r['id']: r['status'] for r in rows}['pr9-sd2-dram-520'], 'outstanding')

    def test_full_level_skips_are_outstanding_unless_covered_by_the_completed_campaign(self):
        p = self.plan()
        regen = 'tests.test_uboot_relocation.FirmwareBacked.test_regenerate_evidence'
        skipped = [(regen, 'opt-in'), ('tests.test_capture_shells.ShellcheckTests.test_shellcheck_clean', 'no tool')]
        _, outstanding = vr.completion(p, SPEC, self.report(skipped=skipped), campaign_complete=True)
        ids = {o['id'] for o in outstanding if o['kind'] == 'skipped-test'}
        self.assertEqual(ids, {'tests.test_capture_shells.ShellcheckTests.test_shellcheck_clean'})
        _, outstanding = vr.completion(p, SPEC, self.report(skipped=skipped), campaign_complete=False)
        self.assertIn(regen, {o['id'] for o in outstanding})

    def affected_plan(self, changes):
        from unittest import mock
        with mock.patch.object(vr, 'changed_files', return_value=list(changes)):
            return vr.plan(args('affected', base='origin/main'), SPEC)

    def test_emulator_pin_changes_escalate_to_full(self):
        """Review finding: a Unicorn/Capstone pin change must select full verification, not documentation checks."""
        p = self.affected_plan(['requirements-firmware.txt'])
        self.assertEqual(p.get('escalated_to'), 'full')
        self.assertTrue(p['full_relocation_campaign'] and p['startup_check'] and p['firmware_required'])
        self.assertIn('requirements-firmware.txt (escalate_to_full)', p['unclaimed'])
        p = self.affected_plan(['requirements-dev.txt'])
        self.assertIsNone(p.get('escalated_to'))

    def test_an_escalated_affected_plan_applies_full_level_skip_accounting(self):
        """Review finding: escalation to full must enforce the same completion requirements as an explicit full."""
        p = self.affected_plan(['tools/no_such_unclaimed_tool.py'])
        self.assertEqual((p['level'], p.get('escalated_to')), ('affected', 'full'))
        shellcheck = 'tests.test_capture_shells.ShellcheckTests.test_shellcheck_clean'
        _, outstanding = vr.completion(p, SPEC, self.report(skipped=[(shellcheck, 'no tool')]), campaign_complete=True)
        self.assertIn(shellcheck, {o['id'] for o in outstanding if o['kind'] == 'skipped-test'})

    def test_post_checkpoint_model_changes_select_the_memory_and_handoff_reproductions(self):
        """Review finding: storage/DMA and peripheral models drive the continuations after checkpoint I."""
        for comp in ('storage-dma-models', 'runtime-peripheral-models', 'relocation-execution', 'runtime-policy',
                     'checkpoint-identity', 'continuation-policy', 'relocation-verifier'):
            closure = vr.closure(SPEC, {comp})
            self.assertTrue({'memory-ownership', 'linux-handoff'} <= closure, comp)

    def test_obligations_selected_by_a_change_have_their_tests_selected(self):
        """Review finding: every required obligation's test module must be in the same plan, or the plan can
        never complete. Checked for each component's own change."""
        for name, comp in SPEC['components'].items():
            p = vr.plan(args('targeted', component=[name]), SPEC)
            selected = set(p['tests'])
            for ob in p['historical']:
                for test in ob.get('tests') or ():
                    module = '.'.join(test.split('.')[:2])
                    self.assertIn(module, selected, (name, ob['id'], test))

    def test_through_applies_to_named_experiments(self):
        """Review finding: --through stops explicitly named experiments as well; '@checkpoint' in a name wins."""
        p = vr.plan(args('targeted', experiment=['koriki-v1.0/sd2-reference', 'stock-221203/sd2-reference@board-init-r-entry'],
                         through='relocated-bss-cleared'), SPEC)
        stops = {f"{e['release']}/{e['scenario']}": e['through'] for e in p['experiments']}
        self.assertEqual(stops['koriki-v1.0/sd2-reference'], 'relocated-bss-cleared')
        self.assertEqual(stops['stock-221203/sd2-reference'], 'board-init-r-entry')

    def test_shared_test_fixtures_select_their_consuming_tests(self):
        """Review finding: a helper or fixture change must select the suites that use it (or escalate)."""
        for path in ('tests/capture_fixture.py', 'tests/lab_fixture.py', 'tests/target_busybox.py',
                     'tests/fixtures/lab-rootfs-pristine.ext4.gz', 'tests/fixtures/make_lab_rootfs.py'):
            p = self.affected_plan([path])
            self.assertIn('tests.test_runtime_capture', p['tests'], path)
            self.assertIn('tests.test_capture_shells', p['tests'], path)
        p = self.affected_plan(['tests/new_shared_helper.py'])                    # unmapped helper: escalates
        self.assertEqual(p.get('escalated_to'), 'full')

    def test_every_obligation_names_a_test_or_a_command(self):
        tests = set()
        import unittest
        sys.path.insert(0, str(vr.ROOT))
        for ob in SPEC['historical_obligations']:
            with self.subTest(obligation=ob['id']):
                self.assertTrue(ob.get('tests') or ob.get('command'))
                for name in ob.get('tests', ()):
                    module, cls, method = name.rsplit('.', 2)
                    suite = unittest.defaultTestLoader.loadTestsFromName(f'{module}.{cls}')
                    self.assertIn(name, vr._ids(suite))


if __name__ == '__main__':
    unittest.main()
