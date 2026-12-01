"""Part 4 memory-ownership evidence: firmware-free consistency checks of the committed evidence (recomputed by
independent code paths) and firmware-backed reproduction of selected experiments."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import boot_memory_validation as bmv  # noqa: E402
import uboot_allocator as alloc  # noqa: E402
import uboot_lmb as lmb  # noqa: E402
import uboot_memory as mem  # noqa: E402

FW = os.environ.get('ATM_FIRMWARE_DIR')
FULL = os.environ.get('ATM_MEMORY_FULL') == '1'


def load(path):
    return json.loads(Path(path).read_text())


class CommittedAllocatorEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load(mem.ALLOCATOR_EVIDENCE)

    def test_every_reference_reproduces_committed_checkpoint_I_and_reconciles(self):
        refs = self.doc['references']
        self.assertEqual(sorted(refs), sorted(f'{r}/{s}' for r, s in mem.REFERENCES))
        for key, row in refs.items():
            self.assertTrue(row['end_checkpoint']['reproduced'], key)
            self.assertTrue(all(row['end_checkpoint']['digests_match'].values()), key)
            self.assertEqual(row['integrity'], dict(findings=[], reconciliation=[]), key)
            self.assertEqual(row['operations']['pending'], 0, key)
            self.assertEqual(row['guard']['violations'], [], key)
            committed = mem.committed_record(*key.split('/'), mem.I)['sha256']
            self.assertEqual(row['end_checkpoint']['sha256'], committed, key)

    def test_payload_equivalence_and_absent_functions(self):
        self.assertTrue(self.doc['equivalent_across_payloads'])
        self.assertEqual(sorted(self.doc['canonical_fingerprints']), sorted(alloc.FUNCTIONS))
        for release, row in self.doc['releases'].items():
            for name, f in row['functions'].items():
                self.assertEqual(f['fingerprint'], self.doc['canonical_fingerprints'][name], (release, name))
            self.assertTrue(row['initial_values']['av_bins_self_linked'])
            self.assertEqual(row['initial_values']['sbrk_base'], 0xffffffff)          # (char*)(-1): no sbrk yet
            self.assertEqual(row['initial_values']['trim_threshold'], alloc.DEFAULT_TRIM_THRESHOLD)

    def test_bins_and_free_chunks_agree_with_the_independent_bin_index(self):
        for key, row in self.doc['references'].items():
            st = row['state_at_I']
            sizes = dict(map(tuple, st['free_chunks']))
            for index, members in st['bins'].items():
                for m in members:
                    if int(index) != 1:
                        self.assertEqual(alloc.bin_index(sizes[m]), int(index), (key, m))
            self.assertEqual(sorted(m for ms in st['bins'].values() for m in ms), sorted(sizes))

    def test_object_history_is_consistent(self):
        for key, row in self.doc['references'].items():
            cols = row['objects']['columns']
            objects = [dict(zip(cols, r)) for r in row['objects']['rows']]
            live = sorted(o['pointer'] for o in objects if o['released_by'] is None)
            self.assertEqual(live, row['live_at_I'], key)
            for o in objects:
                if o['size'] < 1 << 31:
                    self.assertEqual(o['chunk_size'], alloc.request2size(o['size']))
            heap = row['prediction']['heap'], row['prediction']['code']
            for o in objects:
                self.assertTrue(heap[0] <= o['pointer'] - 8 and o['pointer'] + o['size'] <= heap[1], (key, o))

    def test_arena_writes_have_no_unexpected_classes(self):
        for key, row in self.doc['references'].items():
            classes = set(row['arena_writes']) - set(alloc.SUMMARY_KEYS)
            self.assertTrue(classes <= {'allocator', 'user-live', 'unallocated'}, (key, classes))
            self.assertEqual(row['arena_writes']['detail'], [], key)
            self.assertEqual(row['arena_writes']['bounds']['detail_omitted'], 0, key)

    def test_stress_predictions_hold(self):
        for key, suite in self.doc['stress'].items():
            ex = {e['experiment']: e for e in suite['experiments']}
            fit = ex['arena-exhaustion-largest-fit']
            ctx = fit['context']
            self.assertEqual(fit['result']['request'], ctx['end'] - ctx['brk'] - alloc.MINSIZE - 4)
            self.assertEqual(fit['result']['pointer'], ctx['top'] + 8)
            self.assertEqual(fit['result']['brk_after'], ctx['end'])
            self.assertEqual(ex['arena-exhaustion-one-byte-more']['result']['pointer'], 0)
            self.assertEqual(ex['memalign-into-kinfo']['result']['memalign'], ctx['kinfo'])
            fb = ex['framebuffer-allocation-then-free']['result']
            self.assertGreater(fb['framebuffer_before']['nonzero'], 0)
            self.assertEqual(fb['framebuffer_after_free']['nonzero'], 0)       # trim memset cleared it
            guarded = ex['framebuffer-trim-guarded']
            self.assertFalse(guarded['completed'])
            self.assertEqual(guarded['stopped']['terminal']['outcome'], 'prohibited-write')
            self.assertEqual(guarded['stopped']['terminal']['address'], ctx['fb'])
            self.assertEqual(ex['calloc-product-wrap']['result']['chunk_size'], alloc.request2size(0x10000))
            neg = ex['request-sbrk-negative-increment']
            self.assertEqual(neg['stopped']['terminal']['outcome'], 'out-of-bounds-access')
            for e in suite['experiments']:
                self.assertEqual(e['allocator_after']['findings'], [], (key, e['experiment']))
                self.assertEqual(e['classification'], 'synthetic-stress')
                for call in e['calls']:
                    if 'result' in call:
                        self.assertTrue(call['abi_preserved'], (key, e['experiment'], call))


class CampaignRecords(unittest.TestCase):
    """Resume accepts only results bound to the current identity that are not failures; stage 2 waits for stage 1."""

    def test_identity_binding_failures_and_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            r, s = mem.STRESS_RUNS[0]
            self.assertEqual(mem.campaign_jobs('FW', out, 'all', stage=2), [])        # no lifetimes yet
            ident = mem.job_identity('lifetimes', r, s, None)
            job = mem._job('lifetimes', r, s, None)
            path = out / f'lifetimes--{r}--{s}.json'
            row = dict(display=dict(calls=[], bulk=[]))

            def write(result=row, **doc):
                base = dict(campaign_format=mem.CAMPAIGN_FORMAT, identity=ident, job=job, result=result,
                            result_sha256=mem.result_digest(result))
                mem._write_atomic(path, json.dumps(dict(base, **doc)))

            def reason():
                return mem.load_record(path, ident, job)[1]
            write()
            self.assertEqual(mem.load_result(path, ident, job), row)
            self.assertFalse(Path(str(path) + '.tmp').exists())
            self.assertIsNone(mem.load_result(path, '0' * 64))                           # other implementation
            write(campaign_format=2)
            self.assertEqual(reason(), 'other-format')                                   # older record format
            write(result=dict(error='RuntimeError: x'))
            self.assertEqual(reason(), 'failure-record')
            path.write_text('{"truncated": ')
            self.assertEqual(reason(), 'malformed-json')
            path.write_bytes(b'\xff\xfe')
            self.assertEqual(reason(), 'malformed-json')
            mem._write_atomic(path, json.dumps(dict(campaign_format=mem.CAMPAIGN_FORMAT, identity=ident, result=row)))
            self.assertEqual(reason(), 'incomplete-record')                              # no job, no digest
            write(result=[1, 2])
            self.assertEqual(reason(), 'malformed-result')
            write(job=mem._job('lifetimes', r, 'sd0-reference', None))
            self.assertEqual(reason(), 'job-mismatch')
            write(result_sha256='0' * 64)
            self.assertEqual(reason(), 'result-digest-mismatch')                        # corrupted record
            write()
            doc = json.loads(path.read_text())
            doc['result']['display']['calls'].append('edited')                           # edited after writing
            path.write_text(json.dumps(doc))
            self.assertEqual(reason(), 'result-digest-mismatch')
            write()
            stage2 = mem.campaign_jobs('FW', out, 'all', stage=2)
            self.assertEqual(sorted(j[0] for j in stage2 if j[2] == r), ['main-loop', 'stress'])
            dep = dict(identity=ident, result_sha256=mem.result_digest(row))
            for j in stage2:
                self.assertEqual(j[7], row)                                             # dependency passed on
                self.assertEqual(j[6], mem.job_identity(j[0], j[2], j[3], None, dep))  # bound to the result digest

    def test_nested_branch_failures_are_failure_records(self):
        """Review finding: a failed process branch inside a suite must not be admitted on resume."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'suite.json'
            ident = '1' * 64
            for kind, result in (
                    ('stress', dict(experiments=[dict(experiment='a', completed=True),
                                                 dict(experiment='b', error='child killed')])),
                    ('lmb', dict(release='r', result=dict(error='RuntimeError: x', traceback='...')))):
                job = mem._job(kind, 'r', 's', None)
                mem._write_atomic(path, json.dumps(dict(campaign_format=mem.CAMPAIGN_FORMAT, identity=ident, job=job,
                                                        result=result, result_sha256=mem.result_digest(result))))
                self.assertEqual(mem.load_record(path, ident, job)[1], 'failure-record', kind)
            ok = dict(experiments=[dict(experiment='a', completed=True)])
            job = mem._job('stress', 'r', 's', None)
            mem._write_atomic(path, json.dumps(dict(campaign_format=mem.CAMPAIGN_FORMAT, identity=ident, job=job,
                                                    result=ok, result_sha256=mem.result_digest(ok))))
            self.assertEqual(mem.load_record(path, ident, job)[1], 'accepted')

    def test_dependents_are_invalidated_by_a_changed_dependency(self):
        """A3: a stage-2 record stays bound to the stage-1 result it consumed. Re-executing or modifying stage 1 with
        a different (still validly recorded) result changes the stage-2 identities, so the old stage-2 records are
        refused instead of being mixed with the new dependency."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            r, s = mem.STRESS_RUNS[0]
            ident = mem.job_identity('lifetimes', r, s, None)
            path = out / f'lifetimes--{r}--{s}.json'

            def stage1(result):
                mem._write_atomic(path, json.dumps(dict(
                    campaign_format=mem.CAMPAIGN_FORMAT, identity=ident, job=mem._job('lifetimes', r, s, None),
                    result=result, result_sha256=mem.result_digest(result))))
            stage1(dict(display=dict(calls=[], bulk=[]), version=1))
            before = {j[0]: j for j in mem.campaign_jobs('FW', out, 'all', stage=2) if j[2] == r}
            for kind, j in before.items():                                              # a completed dependent
                res = dict(kind=kind)
                mem._write_atomic(j[5], json.dumps(dict(campaign_format=mem.CAMPAIGN_FORMAT, identity=j[6],
                                                        job=mem._job(kind, r, s, None), result=res,
                                                        result_sha256=mem.result_digest(res))))
                self.assertIsNotNone(mem.load_result(j[5], j[6], mem._job(kind, r, s, None)))
            stage1(dict(display=dict(calls=[], bulk=[]), version=2))                      # re-executed, different
            after = {j[0]: j for j in mem.campaign_jobs('FW', out, 'all', stage=2) if j[2] == r}
            for kind, j in after.items():
                self.assertNotEqual(j[6], before[kind][6])
                self.assertEqual(mem.load_record(j[5], j[6], mem._job(kind, r, s, None))[1], 'other-identity')


class CommittedLayoutEvidence(unittest.TestCase):
    def test_independent_recomputation_of_every_ownership_report(self):
        doc = load(mem.LAYOUT_EVIDENCE)
        for key, row in doc['references'].items():
            again = bmv.verify(row['regions'], row['verification']['capacity'], row['accesses'])
            self.assertEqual(again, row['verification'], key)
            self.assertEqual(row['verification']['findings'], [], key)
            self.assertEqual(row['verification']['format'], bmv.FORMAT, key)
            # A1: CPU display stores are owned; DMA is contained in a live buffer but its requester is unresolved.
            self.assertTrue(set(row['verification']['access_counts']) <= {'owned', 'contained-requester-unresolved'},
                            key)
            for access, result in zip(row['accesses'], row['verification']['accesses']):
                if access['kind'] == 'dma-write':           # the transfer is never its own authority
                    self.assertFalse(str(access['writer_region']).startswith('dma-'), key)
                    self.assertNotIn('disagrees', access['authorization'], key)
                    self.assertEqual(access['authorization_basis'], 'containment-only', key)
                    self.assertEqual(result['class'], 'contained-requester-unresolved', key)
                else:
                    self.assertEqual(result['class'], 'owned', key)
            banked = [r for r in row['regions'] if r['id'] == 'exception-stack-reservation'][0]
            self.assertNotIn('are 0 at I', banked['purpose'], key)                  # A6
            self.assertNotIn('concurrent-overlap', {r['relation'] for r in row['verification']['relations']}, key)
            self.assertEqual({r['relation'] for r in row['verification']['relations']
                              if r['relation'] == 'potential-allocator-reachability'} and
                             sorted(r['b'] for r in row['verification']['relations']
                                    if r['relation'] == 'potential-allocator-reachability'),
                             ['framebuffer-active', 'kinfo-structure'], key)

    def test_display_placement(self):
        doc = load(mem.LAYOUT_EVIDENCE)
        for key, row in doc['references'].items():
            d = row['display']
            cap = row['verification']['capacity']
            self.assertEqual(d['kinfo'], cap - 0x500000, key)            # ram_size - (fb 4 MiB + kinfo 1 MiB)
            self.assertEqual(d['fb'], 0x0fc00000, key)                   # DMM-derived 256 MiB - fb_heap_size
            self.assertEqual(d['fb_len'], 640 * 480 * 4, key)
            self.assertEqual(d['fb_reserved'], 0x400000, key)
        cap128 = doc['capacity']['stock-221203/128m']
        self.assertEqual(cap128['terminal']['outcome'], 'out-of-bounds-access')
        clear = cap128['display']['bulk'][0]
        self.assertGreaterEqual(clear['destination'], cap128['capacity'])


class CommittedLmbEvidence(unittest.TestCase):
    def test_analytical_model_reproduces_every_committed_firmware_step(self):
        doc = load(mem.LMB_EVIDENCE)
        for key, suite in doc['isolated'].items():
            for name, case in suite['result']['cases'].items():
                self.assertTrue(case['agrees'], (key, name))
                model = lmb.Model()
                for step in case['steps']:
                    if step.get('op') in (None, 'arch_lmb_reserve'):
                        continue
                    op, args = step['op'], step['args']
                    if op == 'init':
                        model = lmb.Model()
                    elif op == 'arch':
                        arch = next(s for s in case['steps'] if s.get('op') == 'arch_lmb_reserve')
                        lo, hi = arch['interval']
                        self.assertEqual(model.reserve(lo, (hi - lo) % (1 << 32)), step['firmware_result'])
                    elif op != 'board':
                        want = getattr(model, op)(*args)
                        self.assertEqual(want, step['firmware_result'], (key, name, step))
                    self.assertEqual(lmb.decode(model.to_bytes()), step['table'], (key, name, step))

    def test_command_loop_continuation_carries_the_history_forward(self):
        doc = load(mem.LMB_EVIDENCE)
        for key, run in doc['main_loop'].items():
            seeded = run['seeded_history']
            self.assertTrue(seeded['reconciled_at_I'], key)
            heap = run['heap_at_boundary']
            self.assertEqual((heap['findings'], heap['reconciliation']), ([], []), key)
            classes = set(run['arena_writes']) - set(alloc.SUMMARY_KEYS)
            self.assertTrue(classes <= {'allocator', 'user-live', 'unallocated'}, (key, classes))
            self.assertEqual(run['arena_writes']['detail'], [], key)
            for row in run['dma']:                      # classified at commit time, never from the transfer itself
                self.assertTrue(row['destination_class'] in ('live-heap-object', 'svc-stack-at-or-above-sp',
                                                             'relocated-bss') or
                                row['destination_class'].startswith('expected-payload:'), (key, row))
            check = run['access_check']                 # A2: nothing accepted by default
            self.assertEqual(check['unexpected'], [], key)
            self.assertEqual((check['guard_violations'], check['guard_violation_count']), ([], 0), key)
            self.assertEqual(run['lmb_call_rows_omitted'], 0, key)
            self.assertNotIn('unexplained', run['writes_below_arena'], key)
        loads = {l['file']: l for l in doc['main_loop']['koriki-v1.0/sd2-reference']['access_check']['declared_loads']}
        for name in ('uEnv.txt', 'uImage', 'ramdisk.img', 'kernel.dtb'):
            self.assertEqual(loads[name]['coverage'], 'complete', name)
        for name in ('uImage', 'ramdisk.img', 'kernel.dtb'):
            self.assertTrue(loads[name]['content_matches_file'], name)
        self.assertEqual(loads['boot.scr']['coverage'], 'absent-on-card')

    def test_runtime_lmb_boundary(self):
        doc = load(mem.LMB_EVIDENCE)
        for key, run in doc['main_loop'].items():
            self.assertEqual(run['terminal']['outcome'], 'continuation-boundary', key)
            st = run['lmb_state']
            self.assertTrue(st['analytical_replay_agrees'], key)
            self.assertEqual(st['table']['memory']['regions'], [[0, 0x10000000]])
            base, size = st['table']['reserved']['regions'][0]
            self.assertEqual(base, st['arch_sp'] - 0x1000)
            self.assertEqual(base + size, 0x10000000)


class CommandLoopAccessCheck(unittest.TestCase):
    """A2: nothing in the command-loop continuation is accepted by default (firmware-free negative controls)."""

    LOADS = [dict(file='uImage', address=0x7fc0, size=0x100, sha256=None, present=True),
             dict(file='boot.scr', address=0x4400000, size=None, sha256=None, present=False)]
    DISPLAY = dict(fb=0xfc00000, fb_len=0x1000, kinfo=0xfb00000, kinfo_extent=mem.KINFO_EXTENT)

    def check(self, dma=(), outside=None, arena=None, loads=None, guard=None, memory=None):
        mem_bytes = memory or (lambda lo, hi: bytes(hi - lo))
        return mem.check_command_loop_accesses(mem_bytes, loads or self.LOADS, list(dma), outside or {},
                                               arena or {}, self.DISPLAY, guard or {})

    @staticmethod
    def dma(lo, hi, cls, order=0):
        return dict(order=order, destination=lo, end=hi, destination_class=cls)

    def test_complete_payload_from_dma_and_cpu_tail(self):
        out = self.check(dma=[self.dma(0x7fc0, 0x8000, 'expected-payload:uImage')],
                         outside={'payload:uImage': dict(spans=[[0x8000, 0x80c0]])})
        self.assertEqual(out['unexpected'], [])
        row = out['declared_loads'][0]
        self.assertEqual(row['coverage'], 'complete')
        self.assertEqual(out['declared_loads'][1]['coverage'], 'absent-on-card')

    def test_negative_controls(self):
        kinds = lambda out: sorted(u['kind'] for u in out['unexpected'])
        # a transfer outside every declared extent and every live buffer
        self.assertEqual(kinds(self.check(dma=[self.dma(0x0ff10000, 0x0ff10200, 'unexpected-dma')])),
                         ['dma'])
        self.assertEqual(kinds(self.check(dma=[self.dma(0x0dec6000, 0x0dec6200, 'inside-arena-not-a-live-object')])),
                         ['dma'])
        # a payload write that stops short of the declared extent
        out = self.check(dma=[self.dma(0x7fc0, 0x8000, 'expected-payload:uImage')])
        self.assertEqual(kinds(out), ['incomplete-payload-load'])
        self.assertEqual(out['unexpected'][0]['missing'], [[0x8000, 0x80c0]])
        # complete extent but wrong bytes
        loads = [dict(self.LOADS[0], sha256='0' * 64)]
        self.assertEqual(kinds(self.check(dma=[self.dma(0x7fc0, 0x80c0, 'expected-payload:uImage')], loads=loads)),
                         ['payload-content-mismatch'])
        # CPU stores below the arena that are neither stack, U-Boot structure nor payload
        self.assertEqual(kinds(self.check(outside={'unexplained': dict(spans=[[0x100, 0x104]], sites={})})),
                         ['cpu-store-below-arena'])
        # a store above the break outside the display placement, and a non-ordinary arena class
        arena = {'unallocated': dict(spans=[[0xfe00000, 0xfe00004]]), 'freed': dict(spans=[[0xdec6000, 0xdec6004]]),
                 'by_slot': [['unallocated', None, [[0xfe00000, 0xfe00004]]], ['unallocated', None, [[0xfc00000,
                                                                                                    0xfc00004]]]],
                 'bounds': dict(detail_omitted=0)}
        self.assertEqual(kinds(self.check(arena=arena)), ['arena-store', 'store-above-break-outside-display'])
        # a write for a file the card does not have
        self.assertEqual(kinds(self.check(outside={'payload:boot.scr': dict(spans=[[0x4400000, 0x4400004]])})),
                         ['write-for-absent-file'])
        # guard violations and bounded detail are explicit
        self.assertEqual(kinds(self.check(guard=dict(violations=[dict(kind='x')]))), ['guard-violation'])
        self.assertEqual(kinds(self.check(arena=dict(bounds=dict(detail_omitted=3)))), ['bounded-observation'])

    def test_outside_arena_store_classification(self):
        rt = type('Rt', (), {})()
        rt.prediction = dict(sp=0x0debeb40)
        rt.regions = [('replacement-gd', 0x0dec4f08, 0x0dec5000), ('relocated-bss', 0x0ffa5750, 0x0ffef344)]
        w = mem.OutsideArenaWrites(rt, self.LOADS)
        self.assertEqual(w.classify(0x0debe000, 0x0debe004, 0x0debe010), 'svc-stack')    # push below SP
        self.assertEqual(w.classify(0x0de00000, 0x0de00004, 0x0debe010), 'unexplained')  # far below the SP
        self.assertEqual(w.classify(0x0dec4f10, 0x0dec4f14, 0x0debe010), 'u-boot:replacement-gd')
        self.assertEqual(w.classify(0x7fc0, 0x7fc4, 0x0debe010), 'payload:uImage')
        self.assertEqual(w.classify(0x80bc, 0x80c4, 0x0debe010), 'unexplained')          # crosses the extent end
        self.assertEqual(w.classify(0x4400000, 0x4400004, 0x0debe010), 'unexplained')    # absent file: no extent

    def test_expected_loads_come_from_the_unified_model(self):
        loads = {l['file']: l for l in mem.expected_loads('koriki-v1.0', 'sd2-reference')}
        self.assertEqual((loads['uImage']['address'], loads['uImage']['size']), (0x7fc0, 5541472))
        self.assertEqual((loads['ramdisk.img']['address'], loads['ramdisk.img']['size']), (0x1ffffc0, 3818481))
        self.assertEqual((loads['kernel.dtb']['address'], loads['kernel.dtb']['size']), (0x3800000, 28111))
        self.assertFalse(loads['boot.scr']['present'])

@unittest.skipUnless(os.environ.get('ATM_SOURCES_DIR'), 'set ATM_SOURCES_DIR to verify the Part 4 source pins')
class Sources(unittest.TestCase):
    def test_memory_source_pins(self):
        self.assertEqual(mem.verify_sources(os.environ['ATM_SOURCES_DIR']), 11)


@unittest.skipUnless(FW, 'needs ATM_FIRMWARE_DIR with the five expanded images')
class FirmwareBacked(unittest.TestCase):
    def test_static_discovery_matches_committed(self):
        doc = load(mem.ALLOCATOR_EVIDENCE)
        rows = mem.static_allocator(FW)
        for release, row in rows.items():
            committed = doc['releases'][release]
            self.assertEqual(json.loads(json.dumps({k: v for k, v in row.items() if k not in ('display', 'lmb')},
                                                   default=str)), committed, release)

    def test_koriki_sd2_lifetimes_reproduce_committed_row(self):
        doc = load(mem.ALLOCATOR_EVIDENCE)
        row = mem.lifetime_run(FW, 'koriki-v1.0', 'sd2-reference')
        self.assertEqual(json.loads(json.dumps(mem._reference_row(row), default=str)),
                         doc['references']['koriki-v1.0/sd2-reference'])

    def test_lmb_isolated_suite_reproduces(self):
        doc = load(mem.LMB_EVIDENCE)
        row = mem.lmb_suite(FW, 'stock-221203', 'sd2-reference')
        self.assertEqual(json.loads(json.dumps(row, default=str)), doc['isolated']['stock-221203/sd2-reference'])

    @unittest.skipUnless(FULL, 'set ATM_MEMORY_FULL=1 for the complete Part 4 campaign (about 25 minutes, 4 workers)')
    def test_full_campaign_reproduces_all_three_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = mem.run_campaign(FW, tmp, int(os.environ.get('ATM_MEMORY_JOBS', '4')))
            self.assertEqual((report['stage1']['failed'], report['stage2']['failed'], report['stage1']['reused']),
                             ([], [], 0))
            docs = mem.build_evidence(tmp, FW)
        for path, doc in zip((mem.ALLOCATOR_EVIDENCE, mem.LAYOUT_EVIDENCE, mem.LMB_EVIDENCE), docs):
            self.assertEqual(mem.evidence_bytes(doc), path.read_bytes(), path.name)


if __name__ == '__main__':
    unittest.main()
