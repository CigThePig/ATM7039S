"""PR #16 part 1: OpenOyster L0-SYSTEM build logic and operator handling, without hardware.

Static checks of the integration policy (kernel fragment, BusyBox policy, initramfs selection),
the initramfs split and reference manifest on synthetic data, the device-tree resource review
with a negative control (needs dtc), card.py's refusal of the not-yet-issued request, and, when
ATM7039S_SYSTEM_OUTPUT names a finished build, a simulated install and restore of the exact
package. None of this is a hardware test."""
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = ROOT / 'linux/system'
sys.path.insert(0, str(ROOT / 'tests'))
import test_part3_operator as part3_operator  # noqa: E402
card = part3_operator.card


_SYSTEM_MODULE = []


def system_module():
    """Import build_system with the Linux helpers' own 'build' module. Other suites import
    baremetal/build.py under the same name, so the import runs against a scratch module table."""
    if not _SYSTEM_MODULE:
        saved_path = list(sys.path)
        with mock.patch.dict(sys.modules):
            for name in ('build', 'build_bench', 'build_native', 'build_system', 'inventory'):
                sys.modules.pop(name, None)
            sys.path.insert(0, str(SYSTEM))
            import build_system
            _SYSTEM_MODULE.append(build_system)
        sys.path[:] = saved_path
    return _SYSTEM_MODULE[0]


def config(path):
    return dict(line.split('=', 1) for line in path.read_text().splitlines() if line.startswith('CONFIG_'))


class SystemPolicy(unittest.TestCase):
    def test_fragment_keeps_unqualified_functions_off(self):
        c = config(SYSTEM / 'system.config')
        for name in ('SMP', 'SOUND', 'USB_SUPPORT', 'NET', 'SWAP', 'REGULATOR', 'POWER_RESET', 'DEVMEM',
                     'BLK_DEV_WRITE_MOUNTED', 'INPUT_ATC260X_ONKEY', 'ATM7039S_TF1_BENCH', 'FUNCTION_TRACER'):
            self.assertEqual(c.get(f'CONFIG_{name}'), 'n', name)
        for name in ('MMC_OWL', 'MMC_BLOCK', 'MSDOS_PARTITION', 'EFI_PARTITION', 'VFAT_FS', 'EXT4_FS', 'SQUASHFS',
                     'BLK_DEV_LOOP'):
            self.assertEqual(c.get(f'CONFIG_{name}'), 'y', name)

    def test_tree_reuses_the_tested_profiles(self):
        text = (SYSTEM / 'atm7039s-rg35xx-l0-system.dts').read_text()
        self.assertIn('/include/ "../part3/native/atm7039s-rg35xx-l0-periph.dts"', text)
        self.assertIn('atm7039s,read-only;', text)
        for node in ('audio@b0100000', 'usb-glue@b040cd00'):
            self.assertIn(f'/delete-node/ {node};', text)

    def test_busybox_policy_drops_write_and_register_tools(self):
        fragment = (SYSTEM / 'buildroot/board/rg35xx/busybox.fragment').read_text()
        for applet in ('MKE2FS', 'MKDOSFS', 'FDISK', 'DEVMEM', 'I2CSET', 'I2CTRANSFER', 'I2CDETECT', 'WATCHDOG'):
            self.assertIn(f'# CONFIG_{applet} is not set', fragment)

    def test_userspace_targets_the_measured_cpu(self):
        defconfig = (SYSTEM / 'buildroot/configs/openoyster_rg35xx_defconfig').read_text()
        for line in ('BR2_cortex_a9=y', 'BR2_ARM_EABIHF=y', 'BR2_ARM_FPU_NEON=y', 'BR2_TOOLCHAIN_BUILDROOT_MUSL=y',
                     'BR2_KERNEL_HEADERS_6_12=y', 'BR2_REPRODUCIBLE=y'):
            self.assertIn(line, defconfig.splitlines())
        lock = json.loads((SYSTEM / 'userspace-lock.json').read_text())
        self.assertRegex(lock['buildroot']['sha256'], '^[0-9a-f]{64}$')

    def test_initramfs_selection_forbids_what_it_requires_not(self):
        sel = json.loads((SYSTEM / 'initramfs.json').read_text())
        import fnmatch
        for required in sel['required']:
            self.assertFalse(any(fnmatch.fnmatchcase(required, f) for f in sel['forbidden']), required)


class InitramfsSplit(unittest.TestCase):
    """select() and cpio_archive() on a synthetic Buildroot-shaped tarball (no ELF files)."""

    def setUp(self):
        self.bs = system_module()
        self.tmp = Path(tempfile.mkdtemp(prefix='sys-split-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w') as tar:
            def add(name, kind, data=b'', target='', mode=0o755):
                info = tarfile.TarInfo('./' + name)
                info.mode = mode
                if kind == 'dir':
                    info.type = tarfile.DIRTYPE
                elif kind == 'link':
                    info.type, info.linkname = tarfile.SYMTYPE, target
                else:
                    info.size = len(data)
                tar.addfile(info, io.BytesIO(data) if kind == 'file' else None)
            for d in ('bin', 'sbin', 'usr', 'usr/bin', 'usr/sbin', 'etc', 'lib'):
                add(d, 'dir')
            add('bin/busybox', 'file', b'#!busybox')
            add('bin/sh', 'link', target='busybox')
            add('sbin/init', 'link', target='../bin/busybox')
            add('usr/bin/sha256sum', 'link', target='../../bin/busybox')
            add('usr/bin/htop', 'file', b'big tool')
            add('usr/sbin/mkfs.vfat', 'file', b'mkfs')
            add('usr/bin/dangling', 'link', target='/usr/bin/missing')
            add('etc/inittab', 'file', b'::sysinit:/etc/init.d/rcS\n', mode=0o644)
            add('init', 'file', b'#!/bin/sh\n')
            add('lib/ld-musl-armhf.so.1', 'link', target='libc.so')
            add('lib/libc.so', 'file', b'libc')
        (self.tmp / 'rootfs.tar').write_bytes(buf.getvalue())
        self.members = self.bs.tar_members(self.tmp / 'rootfs.tar')

    def test_busybox_links_libraries_and_parents(self):
        sel = dict(busybox_links=True, include=['/init', '/etc/*', '/lib/ld-musl-armhf.so.1', '/usr/bin/dangling'],
                   exclude=[])
        paths, broken = self.bs.select(self.members, sel)
        for p in ('/bin/sh', '/sbin/init', '/usr/bin/sha256sum', '/bin/busybox', '/lib/libc.so', '/usr', '/usr/bin'):
            self.assertIn(p, paths)
        self.assertNotIn('/usr/bin/htop', paths)
        self.assertNotIn('/usr/sbin/mkfs.vfat', paths)
        self.assertNotIn('/usr/bin/dangling', paths)

    def test_archive_is_root_owned_sorted_with_device_nodes(self):
        import initramfs
        paths, _ = self.bs.select(self.members, dict(busybox_links=True, include=['/init'], exclude=[]))
        cpio, gz, count = self.bs.cpio_archive(self.members, paths, {
            '/dev/console': (stat.S_IFCHR | 0o600, (5, 1)), '/usr/libexec/oyster/suite': (0o100755, b'suite')})
        entries = initramfs.parse_cpio(cpio)[:-1]
        names = [e['name'] for e in entries]
        self.assertEqual(names, sorted(names))
        self.assertTrue(all(e['uid'] == 0 and e['gid'] == 0 and e['mtime'] == 0 for e in entries))
        console, = [e for e in entries if e['name'] == 'dev/console']
        self.assertEqual((stat.S_IFMT(console['mode']), console['rdev']), (stat.S_IFCHR, (5, 1)))
        link, = [e for e in entries if e['name'] == 'bin/sh']
        self.assertEqual((stat.S_IFMT(link['mode']), link['data']), (stat.S_IFLNK, b'busybox'))
        self.assertIn('usr/libexec/oyster', names)
        self.assertEqual(gz, self.bs.cpio_archive(self.members, paths, {
            '/dev/console': (stat.S_IFCHR | 0o600, (5, 1)), '/usr/libexec/oyster/suite': (0o100755, b'suite')})[1])

    def test_reference_manifest_excludes_replaced_boot_files(self):
        rows = {n: dict(size=1, sha256='ab' * 32) for n in ('uImage', 'kernel.dtb', 'uEnv.txt')}
        lines = [x for x in self.bs.reference_manifest(rows).splitlines() if not x.startswith('#')]
        locations = [x.split()[2] for x in lines]
        self.assertIn('mmcblk0p1/adb_uImage', locations)
        self.assertIn('koriki-rootfs/bin/busybox', locations)
        self.assertNotIn('mmcblk0p1/RAMDISK.IMG', locations)
        self.assertNotIn('mmcblk0p1/KERNEL.DTB', locations)
        self.assertNotIn('mmcblk0p1/batocera-boot.conf', locations)
        self.assertEqual(locations.count('mmcblk0p1/kernel.dtb'), 1)  # the package's own DTB


@unittest.skipUnless(shutil.which('dtc') and shutil.which('cpp'), 'needs dtc')
class ResourceReview(unittest.TestCase):
    def test_reviewed_tree_passes_and_an_added_overlap_fails(self):
        bs = system_module()
        tmp = Path(tempfile.mkdtemp(prefix='sys-dt-'))
        self.addCleanup(shutil.rmtree, tmp)
        blob, _ = bs.compile_tree(bs.TREE, tmp / 'system.dtb')
        review = bs.resource_review(blob)
        self.assertEqual(review['result'], 'PASS')
        self.assertEqual(len(review['overlaps']), 2)
        # Negative control: re-adding the audio node maps the gamepad's GPIO/MFP window a second time.
        bad = tmp / 'bad.dts'
        bad.write_text(f'/include/ "{bs.TREE}"\n&{{/soc}} {{ audio@b0100000 {{ compatible = "actions,atm7039s-audio"; '
                       'reg = <0xb0100000 0x34>, <0xb01b0000 0x44>; }; };\n')
        rc = subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(tmp / 'bad.dtb'), str(bad)])
        self.assertEqual(rc.returncode, 0)
        review = bs.resource_review((tmp / 'bad.dtb').read_bytes())
        self.assertEqual(review['result'], 'FAIL')
        self.assertTrue(any(o['reviewed'] is None and 'audio' in o['a'] + o['b'] for o in review['overlaps']))


class SystemOperator(part3_operator.Part3OperatorTool):
    def test_system_is_refused_until_an_exact_request_is_issued(self):
        before = self.card_files()
        self.assertIn('L0-SYSTEM', card.PART3_SESSION_PROFILES)
        archive = self.tmp / 'ATM7039S-OPENOYSTER-SYSTEM.zip'
        archive.write_bytes(b'any archive')
        with self.assertRaisesRegex(card.Stop, 'not available for owner confirmation'):
            card.prepare_part3(self.args('L0-SYSTEM', package=str(archive)), raw=b'')
        self.assertEqual(self.card_files(), before)

    @unittest.skipUnless(os.environ.get('ATM7039S_SYSTEM_OUTPUT'), 'set ATM7039S_SYSTEM_OUTPUT to a system build')
    def test_built_system_installs_and_restores(self):
        path = Path(os.environ['ATM7039S_SYSTEM_OUTPUT'])
        package = path / 'ATM7039S-OPENOYSTER-SYSTEM.zip'
        request = path / 'approval-request-l0-system.json'
        original = self.card_files()
        with (mock.patch.object(card, 'L0_SYSTEM_REQUEST', request),
              mock.patch.object(card, 'check_tf1_sector', return_value=dict(file='TF1', status='PASS',
                                                                             detail='fixture'))):
            record = card.prepare_part3(self.args('L0-SYSTEM', package=str(package)), ask=lambda _: str(self.boot),
                                        raw=b'')
            hashes = json.loads(request.read_bytes())['boot_files']
            self.assertEqual(record['files'], {n: r['sha256'] for n, r in hashes.items()})
            card.restore(self.args(), ask=lambda _: str(self.boot), raw=b'')
        self.assertEqual({k.lower(): v for k, v in self.card_files().items()},
                         {k.lower(): v for k, v in original.items()})


# Only the fixture is reused: the Part 3 operator tests run in their own module.
for _name in dir(part3_operator.Part3OperatorTool):
    if _name.startswith('test') and _name not in SystemOperator.__dict__:
        setattr(SystemOperator, _name, None)


if __name__ == '__main__':
    unittest.main()
