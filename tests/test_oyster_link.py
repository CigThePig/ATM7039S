# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""The L0-USB diagnostics link: host tool checks, and the ARM server end to end on a pty.

The path and transfer cases use the same server compiled for the Linux host on a pty.
The packaged ARM binary under qemu-arm is checked separately (qemu-user may not
implement openat2). Neither trial uses the USB gadget, DWC3 or PHY.
"""
import contextlib
import ctypes
import io
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

if os.name == "posix":
    import pty
    import tty

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import oyster_link as ol  # noqa: E402

BINARY = Path(os.environ.get("OYSTER_LINK_BINARY", ROOT / "build/system-usb/oyster-link"))
HOST_BINARY = Path(os.environ.get("OYSTER_LINK_HOST_BINARY", ROOT / "build/system-usb/oyster-link-host"))


def response(ident, verb, data, ok=True, **extra):
    body = dict(id=ident, verb=verb, data=data.decode("latin-1"), bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(), **extra)
    if ok is not None:
        body["ok"] = ok
    return body


class HostChecks(unittest.TestCase):
    def test_valid_answer_returns_exact_bytes(self):
        data = bytes(range(256))
        self.assertEqual(ol.check_response(response(1, "read", data), "read"), data)

    def test_cut_off_answer_is_rejected(self):
        with self.assertRaisesRegex(ol.LinkError, "incomplete"):
            ol.check_response(response(1, "read", b"abc", ok=None), "read")

    def test_corrupted_data_is_rejected(self):
        answer = response(1, "read", b"abcdef")
        answer["data"] = "abcdeX"
        with self.assertRaisesRegex(ol.LinkError, "SHA-256"):
            ol.check_response(answer, "read")
        answer = response(1, "read", b"abcdef")
        answer["bytes"] = 5
        with self.assertRaisesRegex(ol.LinkError, "length"):
            ol.check_response(answer, "read")

    def test_device_error_and_wrong_verb(self):
        with self.assertRaisesRegex(ol.LinkError, "path not allowed"):
            ol.check_response(dict(id=1, verb="read", data="", bytes=0, ok=False,
                                   error="path not allowed"), "read")
        with self.assertRaisesRegex(ol.LinkError, "asked"):
            ol.check_response(response(1, "list", b""), "read")

    def test_noise_is_not_an_answer(self):
        self.assertIsNone(ol.parse_response(b"ATM7039S-HEARTBEAT 3 up"))
        self.assertIsNone(ol.parse_response(b'{"id":1,"verb":"read","data":"ab'))
        self.assertIsNone(ol.parse_response(b"\xff\xfe"))

    def test_kmsg_formatting(self):
        raw = b"3,10,1500000,-;atc260x: probe failed\n SUBSYSTEM=platform\n6,11,2000001,-;hello\n"
        self.assertEqual(ol.format_kmsg(raw), "[    1.500000] ERR    atc260x: probe failed\n"
                                              "[    2.000001] INFO   hello\n")

    def test_line_breaks_in_arguments_are_refused(self):
        link = ol.Link(port=None)
        with self.assertRaisesRegex(ol.LinkError, "line break"):
            link.request("read", "/proc/version\n1 read /dev/mem")


class WindowsSerial(unittest.TestCase):
    def setUp(self):
        self.kernel = mock.Mock()
        self.handle = 0x1F010020F if ctypes.sizeof(ctypes.c_void_p) == 8 else 0x1010020F
        self.kernel.CreateFileW.return_value = self.handle
        patcher = mock.patch.object(ctypes, "WinDLL", return_value=self.kernel, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(ctypes, "get_last_error", return_value=87, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pointer_sized_handle_dcb_and_partial_transfer(self):
        from ctypes import wintypes

        def send(handle, buffer, length, count, overlapped):
            self.assertEqual(handle, self.handle)
            count._obj.value = min(length, 2)
            return 1

        def receive(handle, buffer, length, count, overlapped):
            buffer[0] = 65
            count._obj.value = 1
            return 1

        self.kernel.WriteFile.side_effect = send
        self.kernel.ReadFile.side_effect = receive
        port = ol.WindowsPort("COM15")
        self.assertEqual(self.kernel.CreateFileW.restype, wintypes.HANDLE)
        for name in ("GetCommState", "SetCommState", "SetCommTimeouts", "PurgeComm",
                     "WriteFile", "ReadFile", "CloseHandle"):
            self.assertEqual(getattr(self.kernel, name).argtypes[0], wintypes.HANDLE)
        self.assertEqual(self.kernel.SetCommState.call_args.args[1]._obj.BaudRate, 115200)
        if os.name == "nt":
            self.assertEqual(ctypes.sizeof(self.kernel.SetCommState.call_args.args[1]._obj), 28)
            self.assertEqual(ctypes.sizeof(self.kernel.SetCommTimeouts.call_args.args[1]._obj), 20)
        port.write(b"abc")
        self.assertEqual(self.kernel.WriteFile.call_count, 2)
        self.assertEqual(port.read(0.5), b"A")
        port.close()
        port.close()
        self.kernel.CloseHandle.assert_called_once_with(self.handle)

    def test_initialization_failures_close_handle(self):
        for name in ("GetCommState", "SetCommState", "SetCommTimeouts", "PurgeComm"):
            with self.subTest(api=name):
                api = getattr(self.kernel, name)
                api.return_value = 0
                self.kernel.CloseHandle.reset_mock()
                with self.assertRaisesRegex(OSError, name) as cm:
                    ol.WindowsPort("COM15")
                self.assertEqual(cm.exception.errno, 87)
                self.kernel.CloseHandle.assert_called_once_with(self.handle)
                api.return_value = 1

    def test_zero_write_and_io_failure(self):
        port = ol.WindowsPort("COM15")
        self.addCleanup(port.close)
        with self.assertRaisesRegex(OSError, "no valid progress"):
            port.write(b"abc")
        self.kernel.ReadFile.return_value = 0
        with self.assertRaisesRegex(OSError, "ReadFile"):
            port.read(0.1)


class SnapshotChecks(unittest.TestCase):
    def test_wait_activity_and_timeout(self):
        clock = [0.0]
        port = mock.Mock()
        def read(timeout):
            clock[0] += timeout
            return b""
        port.read.side_effect = read
        activity = mock.Mock()
        with mock.patch.object(ol.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(ol.LinkError, "no answer"):
                ol.Link(port).request("read", "/proc/version", timeout=12, activity=activity)
        self.assertEqual(activity.call_args_list, [mock.call(5.0, 0), mock.call(10.0, 0)])

    def test_snapshot_progress_and_invalid_suite_json(self):
        link = mock.Mock()
        def request(verb, argument=None, **kwargs):
            kwargs["activity"](5, 20)
            return b'{"schema":1,"tests":[' if argument == "/run/oyster/suite.json" else b"data"
        link.request.side_effect = request
        log = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(log):
            manifest = ol.snapshot(link, Path(directory), {})
        self.assertFalse(manifest["items"]["run__oyster__suite.json"]["ok"])
        self.assertIn("invalid suite JSON", manifest["items"]["run__oyster__suite.json"]["error"])
        self.assertIn("waiting 5s, 20 response bytes", log.getvalue())
        total = len(ol.SNAPSHOT) + 1
        self.assertIn(f"{total}/{total} (100%)", log.getvalue())
        self.assertIn("manifest written", log.getvalue())

    def test_optional_media_items_absent_on_other_profiles_is_not_partial(self):
        link = mock.Mock()
        def request(verb, argument=None, **kwargs):
            if argument in ol.OPTIONAL:
                raise ol.LinkError("ERR not found")
            return b'{"schema":1,"tests":[]}' if argument == "/run/oyster/suite.json" else b"data"
        link.request.side_effect = request
        log = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(log):
            manifest = ol.snapshot(link, Path(directory), {})
        self.assertEqual(manifest["missing_required"], [])
        self.assertEqual(ol.incomplete(manifest["items"]), [])
        self.assertTrue(manifest["items"]["proc__asound__cards"]["optional"])
        self.assertIn("ABSENT (optional)", log.getvalue())
        self.assertIn("manifest written — PASS", log.getvalue())
        # A required item failing the same way is still PARTIAL.
        self.assertNotIn("/proc/version", ol.OPTIONAL)

    def test_partial_snapshot_preserves_failure_and_hashes(self):
        link = mock.Mock()

        def request(verb, argument=None, **kwargs):
            if verb == "dmesg":
                return b"6,2,1,-;hello\n"
            if argument == "/proc/interrupts":
                raise OSError("disconnected")
            return b"data"

        link.request.side_effect = request
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            manifest = ol.snapshot(link, out, {})
            self.assertIn("/proc/interrupts", manifest["missing_required"])
            on_disk = json.loads((out / "manifest.json").read_text())
            self.assertEqual(on_disk, manifest)
            for name, row in manifest["items"].items():
                if row["ok"]:
                    self.assertEqual(hashlib.sha256((out / name).read_bytes()).hexdigest(), row["sha256"])
            with self.assertRaisesRegex(ol.LinkError, "must be empty"):
                ol.snapshot(link, out, {})


class FdPort(ol.PosixPort):
    def __init__(self, fd):
        self.fd = fd


class DeviceTest:
    command = ()
    def setUp(self):
        # The test keeps the slave open: with no slave open, the master reads EIO.
        self.master, self.slave = pty.openpty()
        tty.setraw(self.master)
        self.slave_path = os.ttyname(self.slave)
        self.device = subprocess.Popen([*self.command, self.slave_path, "--once"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.link = ol.Link(FdPort(self.master))
        self.files = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.files.cleanup)

    def tearDown(self):
        self.device.kill()
        self.device.wait()
        self.device.stderr.close()
        os.close(self.master)
        os.close(self.slave)

    def test_hello_and_ping(self):
        fields = self.link.hello(timeout=20)
        self.assertEqual(fields["OYSTER_LINK_PROTOCOL"], "1")
        self.assertEqual(fields["OYSTER_LINK_VERBS"], "hello ping read list dmesg")
        self.assertEqual(self.link.request("ping"), b"pong")

@unittest.skipUnless(os.name == "posix" and BINARY.is_file() and shutil.which("qemu-arm"),
                     "needs the ARM oyster-link and qemu-arm")
class ArmSmoke(DeviceTest, unittest.TestCase):
    command = ("qemu-arm", str(BINARY))


@unittest.skipUnless(sys.platform.startswith("linux") and HOST_BINARY.is_file(), "needs the Linux host oyster-link")
class EndToEnd(DeviceTest, unittest.TestCase):
    command = (str(HOST_BINARY),)

    def test_read_is_byte_exact(self):
        path = Path(self.files.name) / "all-bytes.bin"
        data = bytes(range(256)) * 4096 + b"\n\r\"\\end"  # 1 MiB of every byte value
        path.write_bytes(data)
        self.assertEqual(self.link.request("read", str(path), timeout=120), data)
        self.assertEqual(self.link.request("read", "/proc/version"), Path("/proc/version").read_bytes())

    def test_list(self):
        Path(self.files.name, "a.txt").write_text("x")
        Path(self.files.name, "sub").mkdir()
        listing = self.link.request("list", self.files.name).decode().splitlines()
        self.assertEqual(sorted(listing), ["d sub", "f a.txt"])

    def test_paths_outside_the_diagnostic_roots_are_refused(self):
        for path in ("/dev/mem", "/dev/mmcblk0", "/media/mmcblk0p1/x", "/proc/../dev/mem", "/tmp/..",
                     "/sys/../dev/zero", "proc/version", "/procfoo"):
            with self.subTest(path=path), self.assertRaisesRegex(ol.LinkError, "not allowed"):
                self.link.request("read", path)
        with self.assertRaisesRegex(ol.LinkError, "errno 2"):
            self.link.request("read", "/tmp/oyster-link-test-missing")

    def test_containment_checks_links_and_file_types(self):
        root = Path(self.files.name)
        (root / "alias").symlink_to(root / "missing")
        (root / "directory").symlink_to("/proc")
        os.mkfifo(root / "pipe")
        for path in (root / "alias", root / "directory/version", root / "pipe",
                     Path("/proc/self/fd/0"), Path("/etc/shadow")):
            with self.subTest(path=path), self.assertRaisesRegex(ol.LinkError, "not allowed"):
                self.link.request("read", str(path))
        with self.assertRaisesRegex(ol.LinkError, "not allowed"):
            self.link.request("list", str(root / "directory"))

    def test_proc_mounts_and_contained_sysfs_links(self):
        self.assertIn(b" /proc ", self.link.request("read", "/proc/mounts"))
        candidates = sorted(Path("/sys/class").glob("*/*"))
        for node in candidates:
            if node.is_symlink() and node.resolve().is_relative_to("/sys/devices"):
                self.assertEqual(self.link.request("list", str(node)),
                                 self.link.request("list", str(node.resolve())))
                break
        else:
            self.skipTest("no contained sysfs class symlink in this environment")

    def test_transfer_limit_and_recovery(self):
        path = Path(self.files.name) / "large"
        with path.open("wb") as stream:
            stream.truncate(ol.READ_LIMIT + 1)
        with self.assertRaisesRegex(ol.LinkError, "8 MiB"):
            self.link.request("read", str(path), timeout=60)
        self.assertEqual(self.link.request("ping"), b"pong")

    def test_malformed_unknown_and_overlong_requests(self):
        def raw(line):
            os.write(self.master, line)
            while b"\n" not in self.link.pending:
                self.link.pending += self.link.port.read(5)
            answer, self.link.pending = self.link.pending.split(b"\n", 1)
            return json.loads(answer)

        self.assertEqual(raw(b"read /proc/version\n")["error"], "malformed request: <id> <verb> [argument]")
        self.assertEqual(raw(b"01 ping\n")["id"], 0)
        self.assertEqual(raw(b"2 ping\x00 shell\n")["error"], "malformed request: NUL byte")
        self.assertEqual(raw(b"7 shell ls\n")["error"], "unknown verb or argument")
        self.assertEqual(raw(b"8 " + b"x" * 2000 + b"\n")["error"], "request longer than 1024 bytes")
        # The link still answers after bad input.
        self.assertEqual(self.link.request("ping"), b"pong")


if __name__ == "__main__":
    unittest.main()
