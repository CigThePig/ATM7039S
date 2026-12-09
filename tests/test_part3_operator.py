"""PR #12 part 3 Windows operator workflow (baremetal/card.py prepare-part3 / restore / collect) against a simulated
card folder and a synthetic package. Not hardware tests; no card is touched. Runs on Windows CI too."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'baremetal'))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'baremetal' / 'diag'))
import card  # noqa: E402
import legacy_uimage  # noqa: E402


def sha(b):
    return hashlib.sha256(b).hexdigest()


class Part3OperatorTool(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='p3card-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.boot = self.tmp / 'card'
        self.boot.mkdir()
        self.orig = {'uImage': b'original kernel', 'ramdisk.img': b'ramdisk', 'kernel.dtb': b'dtb', 'uEnv.txt': b'env'}
        for n, d in self.orig.items():
            (self.boot / (n.upper() if n != 'uImage' and n != 'uEnv.txt' else n)).write_bytes(d)
        # synthetic package: a stage-shaped uImage (descriptor magic at payload+0x400) and distinct L0 files
        body = bytearray(0x2000)
        body[0x400:0x408] = b'A7RCVDSC'
        self.pkg = self.tmp / 'pkg'
        man = dict(build_identity='p3-test', recovery=dict(build_identity='r3-test', timeout_ms=15000),
                   repository=dict(revision='a' * 40), profiles=[])
        self.files = {}
        for prof in ('R', 'L0'):
            struct.pack_into('<III', body, 0x408, 1, 1 if prof == 'R' else 2, int(prof == 'L0'))
            files = {'uImage': legacy_uimage.build(bytes(body) + prof.encode(), 'kernel', name=b'test')}
            if prof == 'L0':
                files.update({'ramdisk.img': b'l0 ramdisk', 'kernel.dtb': b'l0 dtb', 'uEnv.txt': b'linux env'})
            d = self.pkg / prof / 'boot'
            d.mkdir(parents=True)
            for n, b in files.items():
                (d / n).write_bytes(b)
            man['profiles'].append(dict(id=prof, built=True, name=f'profile {prof}', purpose='test',
                                        boot_files={n: dict(size=len(b), sha256=sha(b)) for n, b in files.items()}))
            self.files[prof] = files
        (self.pkg / 'profiles.json').write_text(json.dumps(man))
        self.approvals = []
        cat = {n: dict(sha256=sha(d)) for n, d in self.orig.items()}
        self.found = dict(status='found', card=dict(id='windows-disk-3', number=3, model='Reader', bus='USB',
                                                    size=32 * 10 ** 9, partitions=[], is_system=False),
                          stage='booted', boot_mount=str(self.boot), share_mount=None, others=[], problems=[])
        for p in [mock.patch.object(card, 'catalogue', lambda: cat), mock.patch.object(card, 'DATA', self.tmp / 'data'),
                  mock.patch.object(card, 'identify', lambda inventory=None: self.found),
                  mock.patch.object(card, 'check_raw', lambda data: [dict(file='sfvd', status='PASS', detail='ok')]),
                  mock.patch.object(card, 'base_record', lambda kind, found: dict(kind=kind)),
                  mock.patch.object(card, 'part3_approvals', lambda: self.approvals)]:
            p.start()
            self.addCleanup(p.stop)

    def args(self, profile='L0', **kw):
        return mock.Mock(**dict(dict(profile=profile, package=str(self.pkg), skip_raw_check=False, original=None), **kw))

    def approve(self, profile, **override):
        entry = dict(profile=profile, approved_by='test', date='2026-12-02', experiment='test')
        entry.update({n: sha(b) for n, b in self.files[profile].items()})
        entry.update(override)
        self.approvals.append(entry)

    def card_files(self):
        return {p.name: p.read_bytes() for p in self.boot.iterdir() if p.is_file()}

    def test_committed_approvals_are_empty(self):
        doc = json.loads((ROOT / 'baremetal/recovery/approvals.json').read_text())
        self.assertEqual(doc['approvals'], [], 'Part 3 must not approve any profile for physical execution')

    @unittest.skipUnless(os.name == 'nt', 'Windows Command Prompt launcher')
    def test_windows_launcher_dispatches_tf1(self):
        missing = self.tmp / 'missing-tf1.zip'
        result = subprocess.run(
            ['cmd.exe', '/d', '/c', 'ATM7039S-BareMetal.cmd', 'prepare-part3',
             '--profile', 'L0-TF1', '--package', str(missing)],
            cwd=ROOT, input='', text=True, capture_output=True, timeout=40)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        expected = ('L0-TF1 requires the original downloaded artifact ZIP'
                    if card.L0_TF1_REQUEST.exists() else 'No usable L0-TF1 experiment request')
        self.assertIn(expected, result.stdout)

    def test_unapproved_profile_changes_nothing(self):
        before = self.card_files()
        with self.assertRaises(card.Stop) as e:
            card.prepare_part3(self.args(), ask=lambda p: str(self.boot), raw=b'')
        self.assertIn('NOT APPROVED', str(e.exception))
        self.assertEqual(self.card_files(), before)
        self.assertFalse((self.tmp / 'data').exists())

    def test_bench_requires_its_pinned_request_and_exact_zip(self):
        before = self.card_files()
        missing = self.tmp / 'no-request.json'
        with mock.patch.object(card, 'L0_BENCH_REQUEST', missing):
            with self.assertRaises(card.Stop) as e:
                card.prepare_part3(self.args('L0-BENCH'), ask=lambda p: str(self.boot), raw=b'')
        self.assertIn('No usable L0-BENCH experiment request', str(e.exception))
        request = self.tmp / 'bench-request.json'
        request.write_text(json.dumps(dict(status='inactive', profile='L0-BENCH', candidate='test-bench',
                                           artifact_zip_sha256='0' * 64)))
        archive = self.tmp / 'ATM7039S-L0-BENCH.zip'
        archive.write_bytes(b'not the reviewed download')
        with mock.patch.object(card, 'L0_BENCH_REQUEST', request):
            with self.assertRaises(card.Stop) as e:
                card.prepare_part3(self.args('L0-BENCH', package=str(archive)), ask=lambda p: str(self.boot), raw=b'')
        self.assertIn('artifact ZIP SHA-256 does not match', str(e.exception))
        self.assertEqual(self.card_files(), before)

    def test_suite_profiles_each_require_their_own_request_and_exact_zip(self):
        before = self.card_files()
        archive = self.tmp / 'ATM7039S-OPENOYSTER-SUITE.zip'
        archive.write_bytes(b'not the reviewed download')
        for profile, attr, candidate in (('L0-NATIVE', 'L0_NATIVE_REQUEST', 'native-drivers'),
                                         ('L0-PERIPH', 'L0_PERIPH_REQUEST', 'forward-ported-peripherals'),
                                         ('L0-SMP', 'L0_SMP_REQUEST', 'smp-cores')):
            self.assertIn(profile, card.PART3_SESSION_PROFILES)
            with mock.patch.object(card, attr, self.tmp / 'no-request.json'):
                with self.assertRaises(card.Stop) as e:
                    card.prepare_part3(self.args(profile, package=str(archive)), raw=b'')
            self.assertIn(f'No usable {profile} experiment request', str(e.exception))
            request = self.tmp / f'{profile}.json'
            request.write_text(json.dumps(dict(status='inactive', profile=profile, candidate=candidate,
                                               artifact_zip_sha256='0' * 64)))
            with mock.patch.object(card, attr, request):
                with self.assertRaises(card.Stop) as e:
                    card.prepare_part3(self.args(profile, package=str(archive)), raw=b'')
            self.assertIn('artifact ZIP SHA-256 does not match', str(e.exception))
            # A request for the other suite profile is never accepted in its place.
            request.write_text(json.dumps(dict(status='inactive', profile='L0-BENCH', candidate='test-bench',
                                               artifact_zip_sha256=card.sha256_file(archive))))
            with mock.patch.object(card, attr, request):
                with self.assertRaises(card.Stop):
                    card.prepare_part3(self.args(profile, package=str(archive)), raw=b'')
        self.assertEqual(self.card_files(), before)

    @unittest.skipUnless(os.environ.get('ATM7039S_SUITE_OUTPUT'), 'requires the built OpenOyster archives')
    def test_built_suite_installs_and_restores_every_profile(self):
        path = Path(os.environ['ATM7039S_SUITE_OUTPUT'])
        package = path / 'ATM7039S-OPENOYSTER-SUITE.zip'
        tools = path / 'ATM7039S-OPENOYSTER-WINDOWS.zip'
        original = self.card_files()
        with zipfile.ZipFile(tools) as archive:
            self.assertIn('ATM7039S-BareMetal.cmd', archive.namelist())
            for profile, attr in (('L0-NATIVE', 'L0_NATIVE_REQUEST'), ('L0-PERIPH', 'L0_PERIPH_REQUEST'),
                                  ('L0-SMP', 'L0_SMP_REQUEST')):
                with self.subTest(profile=profile):
                    name = f'approval-request-{profile.lower()}.json'
                    request = path / name
                    self.assertEqual(archive.read(f'baremetal/recovery/{name}'), request.read_bytes())
                    args = self.args(profile, package=str(package))
                    with (mock.patch.object(card, attr, request),
                          mock.patch.object(card, 'check_tf1_sector',
                                            return_value=dict(file='TF1', status='PASS', detail='fixture'))):
                        record = card.prepare_part3(args, ask=lambda _: str(self.boot), raw=b'')
                        hashes = json.loads(request.read_bytes())['boot_files']
                        self.assertEqual(record['files'], {n: r['sha256'] for n, r in hashes.items()})
                        card.restore(self.args(), ask=lambda _: str(self.boot), raw=b'')
                        self.assertEqual({k.lower(): v for k, v in self.card_files().items()},
                                         {k.lower(): v for k, v in original.items()})

    def test_bench_refuses_a_superseded_request_even_for_its_exact_zip(self):
        before = self.card_files()
        archive = self.tmp / 'ATM7039S-L0-BENCH.zip'
        archive.write_bytes(b'old candidate')
        request = self.tmp / 'bench-request.json'
        request.write_text(json.dumps(dict(status='superseded', profile='L0-BENCH', candidate='test-bench',
                                           artifact_zip_sha256=card.sha256_file(archive))))
        with mock.patch.object(card, 'L0_BENCH_REQUEST', request):
            with self.assertRaisesRegex(card.Stop, 'not available for owner confirmation'):
                card.prepare_part3(self.args('L0-BENCH', package=str(archive)), raw=b'')
        self.assertEqual(self.card_files(), before)

    def test_approval_of_another_profile_or_build_is_not_enough(self):
        self.approve('R')                                        # R approved, L0 requested
        self.approve('L0', **{'kernel.dtb': '0' * 64})           # L0 approved but for a different DTB
        before = self.card_files()
        with self.assertRaises(card.Stop):
            card.prepare_part3(self.args('L0'), ask=lambda p: str(self.boot), raw=b'')
        self.assertEqual(self.card_files(), before)

    def test_approved_l0_installs_four_files_and_restore_reverts_all(self):
        self.approve('L0')
        card.prepare_part3(self.args('L0'), ask=lambda p: str(self.boot), raw=b'')
        got = {k.lower(): v for k, v in self.card_files().items()}
        for n, b in self.files['L0'].items():
            self.assertEqual(got[n.lower()], b)
        self.assertFalse(any(n.endswith('.new') for n in self.card_files()))
        for n in self.orig:
            self.assertEqual((self.tmp / 'data/backup' / f'{n}.koriki-v1.0').read_bytes(), self.orig[n])
        card.restore(self.args(), ask=lambda p: str(self.boot))
        got = {k.lower(): v for k, v in self.card_files().items()}
        self.assertEqual(got, {k.lower(): v for k, v in self.orig.items()})

    def test_l0_approval_is_explicit_and_tied_to_exact_package(self):
        reqfile = self.tmp / 'request.json'
        approvals = self.tmp / 'approvals.json'
        approvals.write_text('{"approvals": []}')
        boot_files = {n: dict(sha256=sha(d), size=len(d)) for n, d in self.files['L0'].items()}
        req = dict(status='inactive', profile='L0', package_build='p3-test', recovery_build='r3-test',
                   source_revision='a' * 40, experiment='test', procedure='guide.md', limitations=[],
                   boot_files=boot_files)
        reqfile.write_text(json.dumps(req))
        expected = 'y'
        before = self.card_files()
        with mock.patch.object(card, 'L0_REQUEST', reqfile), mock.patch.object(card, 'PART3_APPROVALS', approvals):
            with self.assertRaises(card.Stop):
                card.approve_l0(self.args('L1'), ask=lambda _: self.fail('unexpected confirmation'))
            with self.assertRaises(card.Stop):
                card.approve_l0(self.args(), ask=lambda _: '')
            with self.assertRaises(card.Stop):
                card.approve_l0(self.args(), ask=lambda _: 'n')
            for field in ('package_build', 'recovery_build', 'source_revision'):
                reqfile.write_text(json.dumps(dict(req, **{field: 'different'})))
                with self.assertRaises(card.Stop):
                    card.approve_l0(self.args(), ask=lambda _: self.fail('unexpected confirmation'))
            for name in boot_files:
                different = dict(boot_files, **{name: dict(boot_files[name], sha256='0' * 64)})
                reqfile.write_text(json.dumps(dict(req, boot_files=different)))
                with self.assertRaises(card.Stop):
                    card.approve_l0(self.args(), ask=lambda _: self.fail('unexpected confirmation'))
            self.assertEqual(json.loads(approvals.read_text()), {'approvals': []})
            reqfile.write_text(json.dumps(req))
            rec = card.approve_l0(self.args(), ask=lambda _: expected, today='2026-12-02')
            self.assertEqual(json.loads(approvals.read_text())['approvals'], [rec])
            self.approvals.append(rec)
            for profile in ('R', 'B', 'L1', 'L2'):
                self.assertIsNone(card.part3_approval(profile, self.files['L0']))
            for name in boot_files:
                self.assertIsNone(card.part3_approval('L0', dict(self.files['L0'], **{name: bytes()})))
        self.assertEqual(self.card_files(), before)

    def test_approved_r_replaces_only_uimage(self):
        self.approve('R')
        card.prepare_part3(self.args('R'), ask=lambda p: str(self.boot), raw=b'')
        got = {k.lower(): v for k, v in self.card_files().items()}
        self.assertEqual(got['uimage'], self.files['R']['uImage'])
        for n in ('ramdisk.img', 'kernel.dtb', 'uenv.txt'):
            self.assertEqual(got[n], self.orig[{'uenv.txt': 'uEnv.txt'}.get(n, n)])

    def test_inconsistent_package_refused(self):
        self.approve('L0')
        (self.pkg / 'L0/boot/kernel.dtb').write_bytes(b'tampered')
        with self.assertRaises(card.Stop):
            card.prepare_part3(self.args('L0'), ask=lambda p: str(self.boot), raw=b'')

    def test_package_from_ci_zip(self):
        z = self.tmp / card.PART3_PACKAGE
        with zipfile.ZipFile(z, 'w') as f:
            for p in self.pkg.rglob('*'):
                if p.is_file():
                    f.write(p, 'part3/' + str(p.relative_to(self.pkg)).replace('\\', '/'))
        src, files, entry, man = card.load_part3_package('L0', str(z))
        self.assertEqual(files['uImage'], self.files['L0']['uImage'])

    def test_wrong_confirmation_or_baseline_changes_nothing(self):
        self.approve('L0')
        before = self.card_files()
        with self.assertRaises(card.Stop):
            card.prepare_part3(self.args('L0'), ask=lambda p: 'Z', raw=b'')
        (self.boot / 'KERNEL.DTB').write_bytes(b'edited')
        before = self.card_files()
        with self.assertRaises(card.Stop):
            card.prepare_part3(self.args('L0'), ask=lambda p: str(self.boot), raw=b'')
        self.assertEqual(self.card_files(), before)

    def session_fixture(self, profile):
        man = json.loads((self.pkg / 'profiles.json').read_text())
        entry = next(p for p in man['profiles'] if p['id'] == 'L0')
        files = dict(self.files['L0'])
        requests = {
            'L0': ('L0_PART7_REQUEST', 'diagnostic-only'),
            'L0-DEV': ('L0_DEV_REQUEST', 'development-exit'),
            'L0-INPUT': ('L0_INPUT_REQUEST', 'dpad-input'),
            'L0-INPUT-GFX': ('L0_INPUT_GFX_REQUEST', 'dpad-graphics'),
            'L0-UI': ('L0_UI_REQUEST', 'interactive-ui'),
        }
        request_name, candidate = requests[profile]
        dev = profile != 'L0'
        entry.update(id=profile, stage_profile='L0', recovery_build='r3-test',
                     kernel=dict(build_identity='l2-test'), init=dict(identity='i3-test', objects={}))
        if dev:
            files['ramdisk.img'] = profile.encode()
        else:
            entry['init']['diagnostic_format'] = 'l0-cp11-1'
        entry['boot_files'] = {n: dict(size=len(d), sha256=sha(d)) for n, d in files.items()}
        z = self.tmp / f'{profile}-fixture.zip'
        with zipfile.ZipFile(z, 'w') as out:
            out.writestr('profiles.json', json.dumps(man))
            for name, data in files.items():
                out.writestr(f'{profile}/boot/{name}', data)
        req = dict(status='inactive', profile=profile, candidate=candidate,
                   diagnostic_format=None if dev else 'l0-cp11-1', artifact_zip_sha256=sha(z.read_bytes()),
                   package_build='p3-test', source_revision='a' * 40, recovery_build='r3-test',
                   userspace_build='i3-test', kernel_build='l2-test', boot_files=entry['boot_files'],
                   experiment='one-run-test', procedure='guide.md', limitations=['only one test'])
        path = self.tmp / f'{profile}-request.json'
        path.write_text(json.dumps(req))
        patcher = mock.patch.object(card, request_name, path)
        patcher.start()
        self.addCleanup(patcher.stop)
        return self.args(profile, package=str(z), part7=not dev), req, path, files

    def test_bounded_dev_install_requires_one_exact_card_confirmation_then_restores(self):
        args, req, _, files = self.session_fixture('L0-DEV')
        original = self.card_files()
        for answer in ('', 'y', 'Z'):
            with self.assertRaisesRegex(card.Stop, 'card was not confirmed'):
                card.prepare_part3(args, ask=lambda _: answer, raw=b'')
            self.assertEqual(self.card_files(), original)
        answer = mock.Mock(return_value=str(self.boot))
        record = card.prepare_part3(args, ask=answer, raw=b'')
        answer.assert_called_once()
        self.assertEqual(record['approval']['artifact_zip_sha256'], req['artifact_zip_sha256'])
        self.assertEqual(record['approval']['ramdisk.img'], sha(files['ramdisk.img']))
        self.assertEqual(record['approval']['profile'], 'L0-DEV')
        self.assertTrue(list(card.DATA.glob('session-confirmation-*.json')))
        self.assertEqual(self.approvals, [])
        card.restore(self.args(), ask=lambda _: str(self.boot), raw=b'')
        self.assertEqual({k.lower(): v for k, v in self.card_files().items()},
                         {k.lower(): v for k, v in original.items()})

    def test_input_install_checks_exact_archive_and_restores(self):
        for profile in ('L0-INPUT', 'L0-INPUT-GFX', 'L0-UI'):
            with self.subTest(profile=profile):
                args, req, path, _ = self.session_fixture(profile)
                original = self.card_files()
                path.write_text(json.dumps(dict(req, artifact_zip_sha256='wrong')))
                with self.assertRaisesRegex(card.Stop, 'artifact ZIP SHA-256'):
                    card.prepare_part3(args, ask=lambda _: self.fail('unexpected confirmation'), raw=b'')
                self.assertEqual(self.card_files(), original)
                path.write_text(json.dumps(req))
                answer = mock.Mock(return_value=str(self.boot))
                record = card.prepare_part3(args, ask=answer, raw=b'')
                answer.assert_called_once()
                self.assertEqual(record['approval']['profile'], profile)
                self.assertEqual(record['files'], {name: row['sha256'] for name, row in req['boot_files'].items()})
                card.restore(self.args(), ask=lambda _: str(self.boot), raw=b'')
                self.assertEqual({k.lower(): v for k, v in self.card_files().items()},
                                 {k.lower(): v for k, v in original.items()})

    def test_part7_archive_and_identity_checks_precede_confirmation(self):
        args, req, path, _ = self.session_fixture('L0')
        original = self.card_files()
        for key in ('artifact_zip_sha256', 'source_revision', 'userspace_build', 'kernel_build'):
            path.write_text(json.dumps(dict(req, **{key: 'wrong'})))
            with self.assertRaises(card.Stop):
                card.prepare_part3(args, ask=lambda _: self.fail('unexpected confirmation'), raw=b'')
        path.write_text(json.dumps(req))
        args.skip_raw_check = True
        with self.assertRaisesRegex(card.Stop, 'requires the read-only'):
            card.prepare_part3(args, ask=lambda _: self.fail('unexpected confirmation'), raw=b'')
        args.skip_raw_check = False
        record = card.prepare_part3(args, ask=lambda _: str(self.boot), raw=b'')
        self.assertEqual(record['approval']['experiment'], 'one-run-test')
        self.assertNotEqual(self.card_files(), original)

    def test_session_refuses_card_replacement_during_confirmation(self):
        args, _, _, _ = self.session_fixture('L0-DEV')
        original = self.card_files()
        other = dict(self.found, card=dict(self.found['card'], id='different'))
        with mock.patch.object(card, 'identify', side_effect=[self.found, other]):
            with self.assertRaisesRegex(card.Stop, 'target card changed'):
                card.prepare_part3(args, ask=lambda _: str(self.boot), raw=b'')
        self.assertEqual(self.card_files(), original)

    def test_part7_collection_keeps_partial_frames_and_excludes_other_sessions(self):
        import decode_capture

        _, req, _, _ = self.session_fixture('L0')
        media = self.tmp / 'media'
        media.mkdir()
        (media / 'observation.txt').write_text('Linux PASS; diagnostic PARTIAL')
        card.DATA.mkdir()
        first = card.DATA / 'prepare-20261204-120000.json'
        first.write_text(json.dumps({
            'build_identity': req['package_build'], 'card': {'id': 'spare'},
            'approval': {'experiment': req['experiment']},
            'files': {name: row['sha256'] for name, row in req['boot_files'].items()},
            'result': 'prepared: profile L0',
        }))
        restore = card.DATA / 'restore-20261204-120100.json'
        restore.write_text(json.dumps({'card': {'id': 'spare'}, 'result': 'restored'}))
        (card.DATA / 'prepare-20261204-130000.json').write_text(json.dumps({'result': 'prepared: other'}))
        (card.DATA / 'restore-20261204-130100.json').write_text(json.dumps({'card': {'id': 'other'}}))

        def decode(paths, progress, frame_sink):
            self.assertEqual(paths, [media])
            self.assertTrue(progress)
            frame = dict(checkpoint=4, index=1, capture_id=0xa7)
            frame_sink(frame, b'crc-checked symbol bytes')
            frame_sink(frame, b'crc-checked symbol bytes')
            return None, {'attempts': [{'missing': [0]}], '_verified': []}

        args = self.args(part7=True, media=str(media), zip_dir=str(self.tmp), include_media=False)
        with mock.patch.object(decode_capture, 'decode', decode):
            package = card.collect(args)
        with zipfile.ZipFile(package) as z:
            names = z.namelist()
            self.assertEqual(sorted(n for n in names if n.startswith('logs/')),
                             [f'logs/{first.name}', f'logs/{restore.name}'])
            frames = [n for n in names if n.startswith('raw-qr-frames/')]
            self.assertEqual(len(frames), 1)
            self.assertEqual(z.read(frames[0]), b'crc-checked symbol bytes')
            self.assertNotIn('decoded/export.bin', names)
            self.assertEqual(json.loads(z.read('decode-report.json'))['attempts'], [{'missing': [0]}])

    def test_menu_offers_part3(self):
        self.assertEqual(card.menu(ask=lambda p: '5', out=lambda t: None), 'prepare-part3')


if __name__ == '__main__':
    unittest.main()
