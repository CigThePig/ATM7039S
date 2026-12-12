"""PR #16 part 1: OpenOyster L0-SYSTEM build logic and operator handling, without hardware.

Static checks of the integration policy (kernel fragment, BusyBox policy, initramfs selection),
the initramfs split and reference manifest on synthetic data, the device-tree resource review
with a negative control (needs dtc), card.py's refusal of the not-yet-issued request, and, when
ATM7039S_SYSTEM_OUTPUT names a finished build, a simulated install and restore of the exact
package. None of this is a hardware test."""
import hashlib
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


_USB_MODULE = []


def usb_module():
    """build_usb with its own, configured copy of build_system (configure() rebinds module globals)."""
    if not _USB_MODULE:
        saved_path = list(sys.path)
        with mock.patch.dict(sys.modules):
            for name in ('build', 'build_bench', 'build_native', 'build_system', 'build_usb', 'inventory'):
                sys.modules.pop(name, None)
            sys.path.insert(0, str(SYSTEM / 'usb'))
            import build_usb
            build_usb.configure()
            _USB_MODULE.append(build_usb)
        sys.path[:] = saved_path
    return _USB_MODULE[0]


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


class UserspaceIdentity(unittest.TestCase):
    def test_both_userspace_outputs_are_verified(self):
        bs = system_module()
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            outputs = {}
            for name in ("rootfs.tar", "devfs.squashfs"):
                data = name.encode()
                (directory / name).write_bytes(data)
                outputs[name] = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
            manifest = dict(identity="fixture", outputs=outputs)
            (directory / "userspace.json").write_text(json.dumps(manifest))
            self.assertEqual(bs.verify_userspace(directory), manifest)
            for name in outputs:
                path = directory / name
                original = path.read_bytes()
                for changed, message in ((original + b"x", "size mismatch"),
                                         (b"x" + original[1:], "SHA-256 mismatch")):
                    with self.subTest(name=name, message=message):
                        path.write_bytes(changed)
                        with self.assertRaisesRegex(Exception, message):
                            bs.verify_userspace(directory)
                path.write_bytes(original)


@unittest.skipUnless(shutil.which('cc'), 'needs a host C compiler')
class LauncherInput(unittest.TestCase):
    def test_queued_release_and_subsequent_press_survive(self):
        source = (SYSTEM / 'oyster/oyster.c').read_text()
        # Exercise the real input loop against a pipe with evdev-shaped events.
        code = source[source.index("enum key {"):source.index("static void input_close")]
        code += source[source.index("static enum key translate"):source.index("/* -------------------------------------------------------------- utilities */")]
        harness = r'''
#include <errno.h>
#include <linux/input.h>
#include <poll.h>
#include <time.h>
#include <unistd.h>
#include <assert.h>
#define MAX_INPUTS 4
''' + code + r'''
static void send_key(int fd, unsigned short key, int value)
{
    struct input_event ev = {.type=EV_KEY, .code=key, .value=value};
    assert(write(fd, &ev, sizeof(ev)) == sizeof(ev));
}
int main(void)
{
    int p[2];
    assert(pipe(p) == 0);
    inputs[0] = p[0]; input_count = 1;
    send_key(p[1], KEY_DOWN, 1);
    send_key(p[1], KEY_DOWN, 0);
    send_key(p[1], KEY_UP, 1);
    send_key(p[1], KEY_UP, 0);
    assert(key_wait(50) == K_DOWN);
    usleep(450000);
    assert(key_wait(50) == K_UP);
    assert(key_wait(50) == K_NONE);
    send_key(p[1], KEY_DOWN, 1);
    send_key(p[1], KEY_DOWN, 0);
    assert(key_wait(50) == K_DOWN);
    usleep(450000);
    assert(key_wait(50) == K_NONE);
    send_key(p[1], KEY_DOWN, 1);
    assert(key_wait(50) == K_DOWN);
    assert(key_wait(800) == K_DOWN);
    send_key(p[1], KEY_DOWN, 0);
    assert(key_wait(50) == K_NONE);
    close(p[1]);
    assert(key_wait(50) == K_NONE);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as work:
            src = Path(work) / 'input.c'
            exe = Path(work) / 'input'
            src.write_text(harness)
            subprocess.run(['cc', '-Wall', '-Wextra', '-o', exe, src], check=True)
            subprocess.run([exe], check=True, timeout=5)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), 'needs Linux and a host C compiler')
class LauncherCleanup(unittest.TestCase):
    def test_separate_worker_group_is_terminated_and_reaped(self):
        source = (SYSTEM / 'oyster/oyster.c').read_text()
        now = source[source.index("static long long key_now"):source.index("/* Next key press")]
        cleanup = source[source.index("static void signal_app_children"):source.index("static void cleanup_blocked")]
        harness = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
''' + now + cleanup + r'''
int main(void)
{
    int ready[2], status;
    pid_t leader, worker;
    assert(prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0);
    assert(pipe(ready) == 0);
    leader = fork();
    assert(leader >= 0);
    if (!leader) {
        close(ready[0]);
        assert(setsid() >= 0);
        pid_t child = fork();
        assert(child >= 0);
        if (!child) {
            assert(setpgid(0, 0) == 0);
            pid_t self = getpid();
            assert(write(ready[1], &self, sizeof(self)) == sizeof(self));
            for (;;) pause();
        }
        for (;;) pause();
    }
    close(ready[1]);
    assert(read(ready[0], &worker, sizeof(worker)) == sizeof(worker));
    close(ready[0]);
    assert(finish_app(leader) == 143);
    assert(waitpid(-1, &status, WNOHANG) == -1 && errno == ECHILD);
    assert(kill(worker, 0) == -1 && errno == ESRCH);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as work:
            src = Path(work) / 'cleanup.c'
            exe = Path(work) / 'cleanup'
            src.write_text(harness)
            subprocess.run(['cc', '-Wall', '-Wextra', '-o', exe, src], check=True)
            subprocess.run([exe], check=True, timeout=10)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), 'needs Linux and a host C compiler')
class SuiteAtomicExport(unittest.TestCase):
    def test_old_document_survives_failed_write_and_open_reader_survives_rename(self):
        source = (ROOT / 'linux/part3/native/suite.c').read_text()
        code = source[source.index("static int json_write"):source.index("static void export_results")]
        # Redirect only the RAM export path to a temporary test directory.
        code = code.replace('"/run/oyster/', '"./oyster/').replace('"/run/oyster"', '"./oyster"').replace('"/run"', '"."')
        harness = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#define ATM_SUITE_PROFILE "FIXTURE"
#define ATM_BUILD_ID "fixture"
#define TEST_COUNT 1
#define my_syscall4(n,a,b,c,d) renameat(a,b,c,d)
#define my_syscall3(n,a,b,c) unlinkat(a,b,c)
struct result { int status; unsigned int len; char text[1600]; };
struct test { const char *id, *title; struct result result; unsigned int runs; };
static struct test tests[] = {{.id="sample", .title="Sample", .result={.status=0,.len=5,.text="PASS\n"}, .runs=1}};
static const char *status_names[] = {"PASS"};
static void utoa_r(unsigned long n, char *buf) { sprintf(buf, "%lu", n); }
static void append(char *dest, const char *src) { strcat(dest, src); }
static void out(const char *s) { (void)s; }
static int fail_after = -1;
static ssize_t fixture_write(int fd, const void *data, size_t len)
{
    if (fd > 2 && fail_after >= 0) {
        if (fail_after == 0) { errno = ENOSPC; return -1; }
        if (len > (size_t)fail_after) len = (size_t)fail_after;
        fail_after -= (int)len;
    }
    return write(fd, data, len);
}
#define write fixture_write
''' + code + r'''
#undef write
static void read_doc(int fd, char *buf)
{
    ssize_t n = read(fd, buf, 1023);
    assert(n > 0);
    buf[n] = 0;
}
int main(void)
{
    char previous[1024], actual[1024], held[1024];
    int reader, fd;
    export_json();
    reader = open(JSON_FILE, O_RDONLY);
    assert(reader >= 0);
    fd = open(JSON_FILE, O_RDONLY);
    assert(fd >= 0);
    read_doc(fd, previous);
    close(fd);
    assert(strstr(previous, "\"runs\":1"));
    tests[0].runs = 2;
    fail_after = 30;
    export_json();
    fd = open(JSON_FILE, O_RDONLY);
    assert(fd >= 0);
    read_doc(fd, actual);
    close(fd);
    assert(!strcmp(previous, actual));
    fail_after = -1;
    export_json();
    fd = open(JSON_FILE, O_RDONLY);
    assert(fd >= 0);
    read_doc(fd, actual);
    close(fd);
    assert(strstr(actual, "\"runs\":2"));
    read_doc(reader, held);
    close(reader);
    assert(!strcmp(previous, held));
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as work:
            src = Path(work) / 'export.c'
            exe = Path(work) / 'export'
            src.write_text(harness)
            subprocess.run(['cc', '-Wall', '-Wextra', '-o', exe, src], check=True)
            # export_json() also emits per-test console JSON on fd 1. Those
            # records are not the atomically published snapshot document.
            subprocess.run([exe], cwd=work, timeout=5, check=True, stdout=subprocess.DEVNULL)
            document = json.loads((Path(work) / 'oyster' / 'suite.json').read_bytes())
            self.assertEqual(document, {
                'schema': 1, 'profile': 'FIXTURE', 'build': 'fixture',
                'tests': [{'id': 'sample', 'title': 'Sample', 'status': 'PASS',
                           'runs': 2, 'summary': 'PASS', 'lines': []}],
            })
            self.assertEqual(sorted(p.name for p in (Path(work) / 'oyster').iterdir()), ['suite.json'])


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
        # Gamepad clock gate, TWD CMU reads, and (PR #16 part 3) the display's read-only CMU window,
        # which overlaps both the clock controller and the TWD's CMU window.
        self.assertEqual(len(review['overlaps']), 4)
        # Negative control: re-adding the audio node maps the gamepad's GPIO/MFP window a second time.
        bad = tmp / 'bad.dts'
        bad.write_text(f'/include/ "{bs.TREE}"\n&{{/soc}} {{ audio@b0100000 {{ compatible = "actions,atm7039s-audio"; '
                       'reg = <0xb0100000 0x34>, <0xb01b0000 0x44>; }; };\n')
        rc = subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(tmp / 'bad.dtb'), str(bad)])
        self.assertEqual(rc.returncode, 0)
        review = bs.resource_review((tmp / 'bad.dtb').read_bytes())
        self.assertEqual(review['result'], 'FAIL')
        self.assertTrue(any(o['reviewed'] is None and 'audio' in o['a'] + o['b'] for o in review['overlaps']))


class UsbPolicy(unittest.TestCase):
    def test_fragment_is_device_mode_serial_only(self):
        c = config(SYSTEM / 'usb/usb.config')
        for name in ('USB_SUPPORT', 'USB_GADGET', 'USB_DWC3', 'USB_DWC3_GADGET', 'USB_DWC3_ATM7039S', 'GENERIC_PHY',
                     'USB_G_SERIAL'):
            self.assertEqual(c.get(f'CONFIG_{name}'), 'y', name)
        for name in ('USB', 'USB_DWC3_OF_SIMPLE', 'USB_ROLE_SWITCH', 'TYPEC'):
            self.assertEqual(c.get(f'CONFIG_{name}'), 'n', name)
        self.assertFalse([k for k in c if 'NET' in k or 'MASS_STORAGE' in k or 'ETH' in k or 'HOST' in k])

    def test_link_server_has_no_command_execution(self):
        source = (SYSTEM / 'usb/oyster-link.c').read_text()
        for word in ('execve', 'fork(', 'system(', '"/bin/sh"', 'O_WRONLY | O_CREAT', 'unlink(', '/dev/mem'):
            self.assertNotIn(word, source)
        self.assertIn('static const char *const roots[] = { "/proc", "/sys", "/run", "/tmp", "/etc" };', source)


@unittest.skipUnless(shutil.which('dtc') and shutil.which('cpp'), 'needs dtc')
class UsbTree(unittest.TestCase):
    def test_usb_tree_adds_only_the_reviewed_nodes(self):
        usb = usb_module()
        tmp = Path(tempfile.mkdtemp(prefix='usb-dt-'))
        self.addCleanup(shutil.rmtree, tmp)
        native = usb.bs.native
        blobs = [usb.bs.compile_tree(t, tmp / f'{i}.dtb')[0] for i, t in enumerate((native.NATIVE_TREE,
                                                                                    native.PERIPH_TREE))]
        blob, _ = usb.bs.compile_tree(usb.bs.TREE, tmp / 'usb.dtb')
        diff, review = usb.check_tree(*blobs, blob)
        self.assertEqual(review['result'], 'PASS')
        self.assertEqual({(r['change'], r['path']) for r in diff['from_system']}, usb.DT_CHANGES_FROM_SYSTEM)
        # Negative controls: the core without the glue PHY, and the core in OTG mode.
        for name, change in (('nophy', '/delete-property/ phys;'), ('otg', 'dr_mode = "otg";')):
            bad = tmp / f'{name}.dts'
            bad.write_text(f'/include/ "{usb.bs.TREE}"\n&{{/soc/usb-glue@b040cd00/usb@b0400000}} {{ {change} }};\n')
            with self.subTest(name), self.assertRaises(ValueError):
                bad_blob, _ = usb.bs.compile_tree(bad, tmp / f'{name}.dtb')
                usb.check_tree(*blobs, bad_blob)


class SystemOperator(part3_operator.Part3OperatorTool):
    def test_system_is_refused_until_an_exact_request_is_issued(self):
        before = self.card_files()
        self.assertIn('L0-SYSTEM', card.PART3_SESSION_PROFILES)
        archive = self.tmp / 'ATM7039S-OPENOYSTER-SYSTEM.zip'
        archive.write_bytes(b'any archive')
        with self.assertRaisesRegex(card.Stop, 'not available for owner confirmation'):
            card.prepare_part3(self.args('L0-SYSTEM', package=str(archive)), raw=b'')
        self.assertEqual(self.card_files(), before)

    def test_usb_is_refused_until_an_exact_request_is_issued(self):
        before = self.card_files()
        self.assertIn('L0-USB', card.PART3_SESSION_PROFILES)
        archive = self.tmp / 'ATM7039S-OPENOYSTER-USB.zip'
        archive.write_bytes(b'any archive')
        with self.assertRaisesRegex(card.Stop, 'not available for owner confirmation'):
            card.prepare_part3(self.args('L0-USB', package=str(archive)), raw=b'')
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
