# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""The L0-USB diagnostics link: host tool checks, and the ARM server end to end on a pty.

The end-to-end cases run the packaged ARM oyster-link under qemu-arm (user mode) on a
pseudo-terminal in place of /dev/ttyGS0, driven by tools/oyster_link.py. They need the
binary: OYSTER_LINK_BINARY=path, or build/system-usb/oyster-link from build_usb.py.
No USB hardware is involved; the gadget, DWC3 and PHY are not exercised here.
"""
import hashlib
import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
import tty
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import oyster_link as ol  # noqa: E402

BINARY = Path(os.environ.get("OYSTER_LINK_BINARY", ROOT / "build/system-usb/oyster-link"))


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


class FdPort(ol.PosixPort):
    def __init__(self, fd):
        self.fd = fd


@unittest.skipUnless(BINARY.is_file() and shutil.which("qemu-arm"), "needs the ARM oyster-link and qemu-arm")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        # The test keeps the slave open: with no slave open, the master reads EIO.
        self.master, self.slave = pty.openpty()
        tty.setraw(self.master)
        self.slave_path = os.ttyname(self.slave)
        self.device = subprocess.Popen(["qemu-arm", str(BINARY), self.slave_path, "--once"],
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

    def test_malformed_unknown_and_overlong_requests(self):
        def raw(line):
            os.write(self.master, line)
            while b"\n" not in self.link.pending:
                self.link.pending += self.link.port.read(5)
            answer, self.link.pending = self.link.pending.split(b"\n", 1)
            return json.loads(answer)

        self.assertEqual(raw(b"read /proc/version\n")["error"], "malformed request: <id> <verb> [argument]")
        self.assertEqual(raw(b"7 shell ls\n")["error"], "unknown verb or argument")
        self.assertEqual(raw(b"8 " + b"x" * 2000 + b"\n")["error"], "request longer than 1024 bytes")
        # The link still answers after bad input.
        self.assertEqual(self.link.request("ping"), b"pong")


if __name__ == "__main__":
    unittest.main()
