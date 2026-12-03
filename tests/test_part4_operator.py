"""PR #12 part 4 operator workflow: approve-recovery and prepare-recovery (baremetal/card.py) against a simulated
card folder, a synthetic recovery-only package and a temporary approvals file. Not hardware tests; no card is
touched. Runs on Windows CI too."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'baremetal'))
sys.path.insert(0, str(ROOT / 'tools'))
import card  # noqa: E402
import legacy_uimage  # noqa: E402


def sha(b):
    return hashlib.sha256(b).hexdigest()


def stage_image(profile_code=1, payload_kind=0, tag=b'rq'):
    body = bytearray(0x2000)
    body[0x400:0x408] = b'A7RCVDSC'
    struct.pack_into('<III', body, 0x408, 1, profile_code, payload_kind)
    return legacy_uimage.build(bytes(body) + tag, 'kernel', name=b'ATM7039S R test')


class OperatorLogHashTests(unittest.TestCase):
    def test_generated_log_digest_is_the_exact_persisted_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(card, 'DATA', Path(tmp)):
            path, digest = card.write_log('prepare', {'result': 'verified', 'value': 'line one\nline two'})
            raw = path.read_bytes()
            self.assertIn(b'\n', raw)
            self.assertNotIn(b'\r\n', raw)
            self.assertEqual(digest, sha(raw))
            self.assertEqual(card.sha256_file(path), digest)
            self.assertEqual(json.loads(raw)['value'], 'line one\nline two')

    def test_lf_and_crlf_parse_equally_but_have_different_raw_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'old-log.json'
            lf = b'{\n "result": "restored"\n}\n'
            crlf = lf.replace(b'\n', b'\r\n')
            path.write_bytes(crlf)
            self.assertEqual(json.loads(lf), json.loads(crlf))
            self.assertEqual(card.sha256_file(path), sha(crlf))
            self.assertNotEqual(card.sha256_file(path), sha(lf))
            self.assertEqual(path.read_bytes(), crlf)


class RecoveryQualificationOperator(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='p4card-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.boot = self.tmp / 'card'
        self.boot.mkdir()
        self.orig = {'uImage': b'original kernel', 'ramdisk.img': b'ramdisk', 'kernel.dtb': b'dtb', 'uEnv.txt': b'env'}
        for n, d in self.orig.items():
            (self.boot / n).write_bytes(d)
        self.pkg = self.make_package(self.tmp / 'rq', stage_image())
        self.approvals_file = self.tmp / 'approvals.json'
        self.approvals_file.write_text(json.dumps(dict(schema_version=1, approvals=[])))
        self.request_file = self.tmp / 'approval-request-rq.json'
        self.write_request()
        cat = {n: dict(sha256=sha(d)) for n, d in self.orig.items()}
        self.found = dict(status='found', card=dict(id='windows-disk-3', number=3, model='Reader', bus='USB',
                                                    size=32 * 10 ** 9, partitions=[], is_system=False),
                          stage='booted', boot_mount=str(self.boot), share_mount=None, others=[], problems=[])
        for p in [mock.patch.object(card, 'catalogue', lambda: cat), mock.patch.object(card, 'DATA', self.tmp / 'data'),
                  mock.patch.object(card, 'identify', lambda inventory=None: self.found),
                  mock.patch.object(card, 'check_raw', lambda data: [dict(file='sfvd', status='PASS', detail='ok')]),
                  mock.patch.object(card, 'base_record', lambda kind, found: dict(kind=kind)),
                  mock.patch.object(card, 'PART3_APPROVALS', self.approvals_file),
                  mock.patch.object(card, 'RQ_REQUEST', self.request_file)]:
            p.start()
            self.addCleanup(p.stop)

    def make_package(self, d, img, kind=card.RQ_KIND):
        (d / 'R' / 'boot').mkdir(parents=True)
        (d / 'R' / 'boot' / 'uImage').write_bytes(img)
        man = dict(package=kind, build_identity='rq-test', diagnostic_format='rcv-diag-1',
                   recovery=dict(build_identity='r3-new', timeout_ms=15000),
                   profiles=[dict(id='R', built=True, name='RQ', purpose='test',
                                  boot_files={'uImage': dict(size=len(img), sha256=sha(img))})])
        if kind is None:
            del man['package']
        (d / 'profiles.json').write_text(json.dumps(man))
        self.img = img
        return d

    def write_request(self, **over):
        req = dict(active=False, profile='R', package=card.RQ_KIND, files=['uImage'], uImage=sha(self.img),
                   uImage_size=len(self.img), recovery_build='r3-new', diagnostic_format='rcv-diag-1',
                   experiment='Part 4 corrective experiment RQ', procedure='guide')
        req.update(over)
        self.request_file.write_text(json.dumps(req))

    def args(self, **kw):
        return mock.Mock(**dict(dict(profile=None, package=str(self.pkg), skip_raw_check=False, original=None), **kw))

    def approvals(self):
        return json.loads(self.approvals_file.read_text())['approvals']

    def card_files(self):
        return {p.name: p.read_bytes() for p in self.boot.iterdir() if p.is_file()}

    def code(self):
        return 'APPROVE ' + sha(self.img)[:8]

    # ---------------------------------------------------------------------------------------- approval
    def test_approval_requires_the_typed_code_and_records_one_exact_entry(self):
        with self.assertRaises(card.Stop):
            card.approve_recovery(self.args(), ask=lambda p: 'yes')
        with self.assertRaises(card.Stop):
            card.approve_recovery(self.args(), ask=lambda p: '')
        self.assertEqual(self.approvals(), [])
        rec = card.approve_recovery(self.args(), ask=lambda p: self.code(), today='2026-12-02')
        self.assertEqual(self.approvals(), [rec])
        self.assertEqual((rec['profile'], rec['uImage'], rec['package']), ('R', sha(self.img), card.RQ_KIND))
        self.assertIsNone(card.approve_recovery(self.args(), ask=lambda p: self.code()))   # idempotent
        self.assertEqual(len(self.approvals()), 1)

    def test_image_differing_from_the_request_is_refused(self):
        self.write_request(uImage='0' * 64)
        with self.assertRaises(card.Stop):
            card.approve_recovery(self.args(), ask=lambda p: self.code())
        self.assertEqual(self.approvals(), [])

    def test_request_for_a_linux_profile_is_refused(self):
        for over in (dict(profile='L0'), dict(files=['uImage', 'ramdisk.img']), dict(package='part3')):
            self.write_request(**over)
            with self.assertRaises(card.Stop):
                card.approve_recovery(self.args(), ask=lambda p: self.code())
        self.assertEqual(self.approvals(), [])

    def test_image_with_a_linux_payload_or_profile_is_refused_even_if_requested(self):
        for img in (stage_image(profile_code=2), stage_image(payload_kind=1), stage_image(profile_code=4)):
            d = self.tmp / f'bad{sha(img)[:6]}'
            self.pkg = self.make_package(d, img)
            self.write_request()
            with self.assertRaises(card.Stop):
                card.approve_recovery(self.args(), ask=lambda p: self.code())
        self.assertEqual(self.approvals(), [])

    def test_recovery_approval_does_not_authorize_linux_profiles(self):
        card.approve_recovery(self.args(), ask=lambda p: self.code())
        l0 = {'uImage': self.img, 'ramdisk.img': b'r', 'kernel.dtb': b'd', 'uEnv.txt': b'e'}
        for prof in ('L0', 'L1', 'L2'):
            self.assertIsNone(card.part3_approval(prof, l0))
            self.assertIsNone(card.part3_approval(prof, {'uImage': self.img}))

    # ---------------------------------------------------------------------------------------- preparation
    def test_prepare_refused_without_approval(self):
        before = self.card_files()
        with self.assertRaises(card.Stop) as e:
            card.prepare_part3(self.args(), ask=lambda p: str(self.boot), raw=b'', kind=card.RQ_KIND)
        self.assertIn('NOT APPROVED', str(e.exception))
        self.assertEqual(self.card_files(), before)

    def test_approved_image_installs_only_uimage_and_restore_reverts(self):
        card.approve_recovery(self.args(), ask=lambda p: self.code())
        rec = card.prepare_part3(self.args(), ask=lambda p: str(self.boot), raw=b'', kind=card.RQ_KIND)
        self.assertEqual(rec['package_kind'], card.RQ_KIND)
        got = self.card_files()
        self.assertEqual(got['uImage'], self.img)
        for n in ('ramdisk.img', 'kernel.dtb', 'uEnv.txt'):
            self.assertEqual(got[n], self.orig[n])
        card.restore(self.args(), ask=lambda p: str(self.boot))
        self.assertEqual(self.card_files(), self.orig)

    def test_previous_approved_image_cannot_satisfy_a_new_request(self):
        """Corrective phase 2: an approval left on this computer for the previous recovery image must not let
        option 7 install that image once the request names a newer one."""
        card.approve_recovery(self.args(), ask=lambda p: self.code())       # old image approved (r3-new here)
        old_pkg, old_img = self.pkg, self.img
        new_img = stage_image(tag=b'rq-diag-2')
        new_pkg = self.make_package(self.tmp / 'rq2', new_img)
        self.write_request(uImage=sha(new_img), uImage_size=len(new_img), recovery_build='r3-new')
        before = self.card_files()
        with self.assertRaises(card.Stop) as e:
            card.prepare_part3(self.args(package=str(old_pkg)), ask=lambda p: str(self.boot), raw=b'',
                               kind=card.RQ_KIND)
        self.assertIn('NOT the image named in the current approval request', str(e.exception))
        self.assertEqual(self.card_files(), before)
        # the new image still needs its own explicit approval
        with self.assertRaises(card.Stop) as e:
            card.prepare_part3(self.args(package=str(new_pkg)), ask=lambda p: str(self.boot), raw=b'',
                               kind=card.RQ_KIND)
        self.assertIn('NOT APPROVED', str(e.exception))
        self.assertEqual(self.card_files(), before)
        self.assertNotEqual(sha(old_img), sha(new_img))

    def test_packages_cannot_be_confused(self):
        part3 = self.make_package(self.tmp / 'p3', stage_image(tag=b'old'), kind=None)
        with self.assertRaises(card.Stop):
            card.load_part3_package('R', str(part3), kind=card.RQ_KIND)
        with self.assertRaises(card.Stop):
            card.load_part3_package('R', str(self.tmp / 'rq'), kind='part3')

    def test_package_from_github_artifact_zip(self):
        z = self.tmp / card.RQ_PACKAGE
        with zipfile.ZipFile(z, 'w') as f:
            for p in self.pkg.rglob('*'):
                if p.is_file():
                    f.write(p, str(p.relative_to(self.pkg)).replace('\\', '/'))   # artifact zips have no top folder
        src, files, entry, man = card.load_part3_package('R', str(z), kind=card.RQ_KIND)
        self.assertEqual(files['uImage'], self.img)

    def test_menu_offers_approval_and_preparation(self):
        self.assertEqual(card.menu(ask=lambda p: '6', out=lambda t: None), 'approve-recovery')
        self.assertEqual(card.menu(ask=lambda p: '7', out=lambda t: None), 'prepare-recovery')
        self.assertEqual(card.menu(ask=lambda p: '5', out=lambda t: None), 'prepare-part3')


class CommittedRequest(unittest.TestCase):
    def test_committed_request_is_inactive_profile_r_and_not_preapproved(self):
        req = json.loads((ROOT / 'baremetal/recovery/approval-request-rq.json').read_text())
        self.assertFalse(req['active'])
        self.assertEqual((req['profile'], req['files'], req['package']), ('R', ['uImage'], card.RQ_KIND))
        self.assertEqual(len(req['uImage']), 64)
        approvals = json.loads((ROOT / 'baremetal/recovery/approvals.json').read_text())['approvals']
        self.assertEqual(approvals, [])
        self.assertNotEqual(req['uImage'], req['supersedes_for_testing']['uImage'])


if __name__ == '__main__':
    unittest.main()
