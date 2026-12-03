"""All ADB operations use a simulator. The process-limit test runs only Python."""
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from adb_research import evidence, offline, parsers, policy, shutdown, transport
from adb_research.__main__ import main


SECRET = "SERIAL-DEMO-PRIVATE"
BOOT = "ea0aaf71-c223-44f0-980f-f3c7a9d15e25"
MODEL = policy.MODEL.encode() + b"\0"
COMPAT = b"actions,gs705a\0actions,atm7059a\0"
IDENTITY = f"3.10.37\n{policy.BUILD}\narmv7l\n0\n{BOOT}\n".encode()


def hex_text(data):
    return data.hex(" ").encode()


SEPARATOR = b"\n" + policy.SEP.encode() + b"\n"
SECTIONS = {
    "ID-01": IDENTITY,
    "ID-02": SEPARATOR.join((hex_text(MODEL), hex_text(COMPAT))),
    "ID-03": ("boot_dev=sd2 androidboot.bootdev=sd console=ttyS3 "
              f"allenS500=1 androidboot.serialno={SECRET}").encode(),
    "CPU-01": SEPARATOR.join((b"processor: 0\nCPU part: 0xc09\nprocessor: 1\nCPU part: 0xc09\n"
                             b"processor: 2\nCPU part: 0xc09\nprocessor: 3\nCPU part: 0xc09\n"
                             + f"Serial: {SECRET}".encode(),
                             b"0-3", b"0-3", b"0-3", b"cpu@0\ncpu@1")),
    "CPU-02": b"240000\n1008000\nperformance\n",
    "MEM-01": b"MemTotal: 237548 kB\nCmaFree: 22044 kB",
    "MEM-02": SEPARATOR.join((b"00 00 00 01", b"00 00 00 01", b"00 00 00 00 10 00 00 00",
                             b"00000000-0fffffff : System RAM")),
    "LOG-01": (f"[ 0.000000] Kernel command line: androidboot.serialno={SECRET}\n"
               "[ 0.000000] Memory: 150452k/150452k available, 111692k reserved, 0K highmem\n"
               "[ 4.500000] adb_bind_config\n[ 0.367617] SMP: Total of 4 processors activated.").encode(),
    "STO-01": SEPARATOR.join((b"major minor blocks name\n179 0 100000 mmcblk0\n179 1 90000 mmcblk0p1",
                             b"/dev/mmcblk0p1 /boot vfat rw,relatime 0 0\n"
                             b"/dev/loop1 / ext4 rw 0 0\nprivate /home/alice/private ext4 rw 0 0",
                             b"../devices/b0238000.mmc/mmc_host/mmc0/emmc_boot_card/block/mmcblk0", b"SD")),
    "FB-01": SEPARATOR.join((b"0 owlfb\n1 owlfb", b"640,960\n32", b"1280,1440\n32")),
    "DEV-01": b"/sys/bus/i2c/devices/i2c-1\n/sys/class/mmc_host/mmc0",
}


class FakeADB:
    def __init__(self):
        self.rows = [f"{SECRET} device product:android transport_id:23"]
        self.usb = True
        self.frames = SECTIONS.copy()
        self.errors = {}
        self.calls = []
        self.remote = []
        self.host_failure = None

    def __call__(self, _adb, args, seconds, limit, heartbeat):
        self.calls.append(args)
        if args == ("version",):
            return transport.Result(0, b"Android Debug Bridge version 1.0.41\n", b"")
        if args == ("devices", "-l"):
            if self.host_failure:
                raise self.host_failure
            return transport.Result(0, ("\n".join(["List of devices attached", *self.rows]) + "\n").encode(), b"")
        if args == ("-d", "get-state"):
            return transport.Result(0, b"device\n", b"") if self.usb else transport.Result(1, b"", b"no USB")
        if args == ("-d", "get-serialno") or (args[0] == "-t" and args[-1] == "get-serialno"):
            return transport.Result(0, (SECRET + "\n").encode(), b"")
        if args[:4] != ("-t", "23", "shell", "-T"):
            raise AssertionError("unexpected simulated operation")
        self.remote.append(args[-1])
        for key, probe in policy.PROBES.items():
            if probe.command and probe.command + "; atm_rc=" in args[-1]:
                failure = self.errors.get(key)
                if isinstance(failure, BaseException):
                    raise failure
                if failure:
                    return failure
                return transport.Result(0, self.frames[key] + b"\n__ATM_RESULT__:0\n", b"")
        raise AssertionError("not from fixed registry")


class TransportTests(unittest.TestCase):
    def session(self, adb=None):
        adb = adb or FakeADB()
        return transport.USBSession("fake adb", runner=adb, owner_approved=True), adb

    def test_explicit_approval_before_transport(self):
        adb = FakeADB()
        with self.assertRaises(policy.Denied):
            transport.USBSession("fake adb", runner=adb)
        self.assertFalse(adb.calls)

    def test_no_candidates(self):
        session, fake = self.session()
        fake.rows = []
        with self.assertRaisesRegex(transport.TransportError, "absent"):
            session.open()
        self.assertFalse(fake.remote)

    def test_ambiguous_and_network_and_emulator(self):
        for rows in ([f"{SECRET} device transport_id:23", "other device transport_id:24"],
                     ["192.0.2.2:5555 device transport_id:23"],
                     ["emulator-5554 device transport_id:23"],
                     [f"{SECRET} device transport_id:23 transport_id:99"]):
            with self.subTest(rows=rows):
                session, fake = self.session()
                fake.rows = rows
                with self.assertRaises(transport.TransportError):
                    session.open()
                self.assertFalse(fake.remote)

    def test_spoofed_product_with_no_usb(self):
        session, fake = self.session()
        fake.usb = False
        with self.assertRaises(transport.TransportError):
            session.open()
        self.assertFalse(fake.remote)

    def test_unauthorized_offline_and_missing_transport(self):
        for row in ("unauthorized transport_id:23", "offline transport_id:23", "device product:android"):
            with self.subTest(row=row):
                session, fake = self.session()
                fake.rows = [f"{SECRET} {row}"]
                with self.assertRaises(transport.TransportError):
                    session.open()
                self.assertFalse(fake.remote)

    def test_unrelated_kernel_stops_before_device_tree(self):
        session, fake = self.session()
        fake.frames["ID-01"] = IDENTITY.replace(b"3.10.37", b"6.12.00")
        with self.assertRaisesRegex(transport.TransportError, "unrecognized"):
            session.open()
        self.assertEqual(len(fake.remote), 1)
        self.assertFalse(session.active)

    def test_unrelated_device_tree_even_with_kernel_match(self):
        session, fake = self.session()
        fake.frames["ID-02"] = SEPARATOR.join((hex_text(b"Nexus 4\0"), hex_text(COMPAT)))
        with self.assertRaisesRegex(transport.TransportError, "unrecognized"):
            session.open()
        self.assertFalse(session.active)

    def test_koriki_all_requested_operations_and_no_selector_input(self):
        session, fake = self.session()
        identity, dt = session.open()
        self.assertEqual(identity["uid"], 0)
        self.assertEqual(dt["model"], policy.MODEL)
        for key in policy.plan("full"):
            result = session.measure(key)
            self.assertTrue(evidence.PAYLOADS[key](result), key)
            self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(SECRET, json.dumps(session.audit))
        self.assertNotIn(BOOT, json.dumps(session.audit))
        self.assertTrue(all("boot_id" in cmd for cmd in fake.remote))
        self.assertTrue(all(SECRET not in cmd for cmd in fake.remote))

    def test_unknown_ids_metacharacters_and_firmware(self):
        session, fake = self.session()
        session.open()
        for key in ("THM-01", "PWR-01", "CLK-01", "CPU-04", "ID-02", "../proc/sys", "MEM-01; reboot"):
            with self.assertRaises(policy.Denied):
                session.measure(key)
        with self.assertRaises(policy.Denied):
            session.measure("MEM-01", profile="garlicos")
        self.assertEqual(len(fake.remote), 2)

    def test_reconnection_invalidates_lease(self):
        session, fake = self.session()
        session.open()
        fake.rows = [f"{SECRET} device transport_id:24"]
        with self.assertRaisesRegex(transport.TransportError, "disconnected"):
            session.measure("MEM-01")
        fake.rows = [f"{SECRET} device transport_id:23"]
        with self.assertRaises(policy.Denied):
            session.measure("MEM-01")
        with self.assertRaises(policy.Denied):
            session.open()

    def test_identity_change_and_expiry(self):
        session, fake = self.session()
        session.open()
        fake.errors["MEM-01"] = transport.Result(90, transport.BOOT_MISMATCH + b"\n", b"")
        with self.assertRaisesRegex(transport.TransportError, "boot identity changed"):
            session.measure("MEM-01")
        session, fake = self.session()
        session.open()
        session.started -= policy.SESSION_SECONDS + 1
        with self.assertRaises(transport.TransportError):
            session.measure("MEM-01")
        self.assertFalse(session.active)

    def test_timeout_oversize_cancel_and_unreliable_completion(self):
        outcomes = [
            transport.TransportError("timed-out", "ignored"),
            transport.TransportError("truncated", "ignored"),
            KeyboardInterrupt(),
            transport.Result(0, b"MemTotal: 1 kB", b""),
            transport.Result(1, b"MemTotal: 1 kB\n__ATM_RESULT__:0\n", b""),
        ]
        for outcome in outcomes:
            with self.subTest(outcome=type(outcome).__name__):
                session, fake = self.session()
                session.open()
                fake.errors["MEM-01"] = outcome
                with self.assertRaisesRegex(transport.TransportError, "remote-state-uncertain"):
                    session.measure("MEM-01")
                self.assertFalse(session.active)
                self.assertEqual(len(fake.remote), 3)

    def test_known_legacy_failure_does_not_leak_stderr(self):
        session, fake = self.session()
        session.open()
        fake.errors["MEM-01"] = transport.Result(0, b"\n__ATM_RESULT__:1\n",
                                                   f"Permission denied /home/{SECRET}".encode())
        with self.assertRaises(transport.TransportError) as record:
            session.measure("MEM-01")
        self.assertEqual(record.exception.status, "permission-denied")
        self.assertNotIn(SECRET, str(record.exception))
        self.assertTrue(session.active)

    def test_operation_budget_is_bounded(self):
        session, fake = self.session()
        session.open()
        for _ in range(policy.MAX_OPERATIONS):
            session.measure("USB-01")
        with self.assertRaises(policy.Denied):
            session.measure("USB-01")
        self.assertEqual(len(fake.remote), 2)

    def test_concurrent_host_session_is_denied(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("adb_research.transport.tempfile.gettempdir", return_value=directory):
            with transport.operator_lock():
                with self.assertRaises(policy.Denied), transport.operator_lock():
                    self.fail("concurrent session admitted")
            with transport.operator_lock():
                pass

    def test_real_host_process_limits_do_not_invoke_adb(self):
        with self.assertRaisesRegex(transport.TransportError, "truncated"):
            transport.run_process(sys.executable, ("-c", "print('x'*20000)"), 3, 64)
        with self.assertRaisesRegex(transport.TransportError, "timed-out"):
            transport.run_process(sys.executable, ("-c", "import time;time.sleep(10)"), 0.15, 8192)
        result = transport.run_process(sys.executable, ("-c", "print('small')"), 3, 64)
        self.assertEqual(result.stdout.strip(), b"small")


class ParserTests(unittest.TestCase):
    def test_crlf_and_count_validation(self):
        data = SECTIONS["CPU-01"].replace(b"\n", b"\r\n")
        self.assertEqual(parsers.topology(data)["online"], [0, 1, 2, 3])
        with self.assertRaises(ValueError):
            parsers.topology(data[:20])
        with self.assertRaises(ValueError):
            parsers.cpu_mask("0-3,1")

    def test_binary_dt_and_wrong_encoding(self):
        self.assertEqual(parsers.device_tree(SECTIONS["ID-02"])["model"], policy.MODEL)
        with self.assertRaises(ValueError):
            parsers.of_strings("61")
        with self.assertRaises(UnicodeError):
            parsers.text(b"\xff")

    def test_duplicate_fields_wrong_units_and_large_int(self):
        for value in ("MemTotal: 1 MB", "MemTotal: 1 kB\nMemTotal: 3 kB",
                      "MemTotal: 99999999999999999999999 kB"):
            with self.assertRaises(ValueError):
                parsers.memory_accounting(value)
        with self.assertRaises(ValueError):
            parsers.boot_args("boot_dev=sd2 boot_dev=sd0")

    def test_contradictions_preserved_without_collapsing_semantics(self):
        data = SECTIONS["MEM-02"].replace(b"0fffffff", b"07ffffff")
        result = parsers.memory_extent(data)
        self.assertFalse(result["sources_agree"])
        self.assertEqual(result["dt_size_bytes"], 256 * 1024**2)
        self.assertEqual(result["system_ram"][0]["size"], 128 * 1024**2)

    def test_registration_rejects_unexpected_path(self):
        with self.assertRaises(ValueError):
            parsers.registration(b"/sys/class/input/event0\n/dev/mem")

    def test_logs_project_only_known_facts(self):
        incoming = SECTIONS["LOG-01"] + b"\nuser=alice password=secret IP=192.0.2.1\n"
        result = parsers.log_summary(incoming.decode())
        self.assertEqual(result["boot_available_kib"], 150452)
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(result["smp_activated"], 4)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def capture(self, fields, origin="simulated", source="test-fixture"):
        cap = evidence.Capture(self.base, origin=origin, source=source)
        for key, val in fields.items():
            cap.add(key, "success", val)
        return cap.finish(True)

    def test_partial_and_public_projection(self):
        cap = evidence.Capture(self.base, origin="simulated", source="test-fixture")
        cap.add("MEM-01", "success", {"unit": "KiB", "fields": {"MemTotal": 20}})
        self.assertEqual(evidence.open_capture(cap.path)["state"], "open")
        cap.add("LOG-01", "remote-state-uncertain", cause="timed-out")
        obj = cap.finish(False)
        public = evidence.export(obj, self.base)
        self.assertEqual(evidence.open_capture(public)["state"], "partial-capture")
        self.assertEqual(evidence.open_capture(public)["origin"], "simulated")

    def test_integrity_and_unknown_fields_even_if_rehashed(self):
        item = self.capture({"LOG-01": {"smp_activated": 4}})
        item["observations"][0]["data"]["private"] = "test password; aa:bb:cc:dd:ee:ff /home/a x=192.0.2.1"
        with self.assertRaisesRegex(ValueError, "integrity"):
            evidence.validate(item)
        row = item["observations"][0]
        row["sha256"] = evidence.digest({k: v for k, v in row.items() if k != "sha256"})
        item["sha256"] = evidence.digest({k: v for k, v in item.items() if k != "sha256"})
        with self.assertRaisesRegex(ValueError, "public data"):
            evidence.validate(item)

    def test_duplicate_jsons_and_catalogue_does_not_control_registry(self):
        file = self.base / "measurements.json"
        file.write_text('{"id":"THM-01","id":"CPU-01","admission":"approved"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            evidence.read_json(file)
        with self.assertRaises(policy.Denied):
            policy.plan("measure", "THM-01")

    def test_real_v3_projection_and_utf16_log_import(self):
        _, obj = offline.import_v3(offline.V3_REFERENCE, self.base)
        observed = {item["id"]: item for item in obj["observations"]}
        self.assertEqual(obj["state"], "complete")
        self.assertEqual(observed["ID-02"]["data"]["model"], policy.MODEL)
        self.assertEqual(observed["MEM-01"]["data"]["fields"]["MemTotal"], 237548)
        self.assertEqual(observed["STO-01"]["data"]["controller"], "b0238000")
        self.assertEqual(observed["FB-01"]["data"]["framebuffers"][0]["virtual_height_px"], 960)
        file = self.base / "prior.log"
        file.write_text(SECTIONS["LOG-01"].decode(), encoding="utf-16")
        _, logged = offline.import_log(file, self.base)
        self.assertNotIn(SECRET, json.dumps(logged))

    def test_comparison_distinguishes_missing_changed_incompatible(self):
        a = self.capture({"MEM-01": {"unit": "KiB", "fields": {"MemTotal": 42, "MemFree": 8}},
                          "LOG-01": {"boot_available_kib": 12}})
        b = self.capture({"MEM-01": {"unit": "KiB", "fields": {"MemTotal": 42, "CmaFree": 7}},
                          "LOG-01": {"boot_available_kib": 13}})
        result = {row["id"]: row for row in offline.compare(a, b)["measurements"]}
        self.assertEqual(result["MEM-01"]["status"], "partial-overlap")
        self.assertEqual(result["LOG-01"]["status"], "different")
        c = self.capture({"MEM-01": {"unit": "KiB", "fields": {"MemTotal": 42}}},
                         origin="prior-log", source="provided-koriki-log")
        self.assertTrue(any(x["status"] == "incompatible" for x in offline.compare(a, c)["measurements"]))
        self.assertEqual(offline.compare(a, a)["measurements"][0]["status"], "equal")

    def test_shutdown_zero_vs_unattempted_and_decoded_trace_projection(self):
        cases = shutdown.investigate()
        self.assertEqual(cases["historical_shared_class"], ["OBS-005", "OBS-007"])
        self.assertIsNone(cases["cases"][3]["operations"][-1]["observed"])
        self.assertEqual(shutdown.operation("SYS_CTL3", "verified", 0, 0, 0)["observed"], 0)
        path = self.base / "export.json"
        part6 = {"format": "A7DX", "schema": 1, "observations": {
            "experiment": "PR12-P7-L0-shutdown-diagnostics", "format": "l0-cp11-1", "profile": "L0",
            "backend": "SIMULATED"}, "sections": {key: {"crc_ok": True} for key in
                                                 ("OBSV", "CTHD", "CTOP", "CTXF", "CTGT")},
                 "l0_termination": {"schema": "l0-cp11-1", "simulated": True,
                                    "en_s1_command_issued": False, "dropped": 0,
                                    "transfers": [], "operations": [
                                        {"register": 0, "classification": "verified", "observed": 0},
                                        {"register": 3, "classification": "unchanged",
                                         "before": 0x4080, "expected": 0x0080, "observed": 0x4080},
                                        {"register": 1, "classification": "unattempted"}]},
                 "userspace_report": SECRET}
        path.write_text(json.dumps(part6), encoding="utf-8")
        result = shutdown.investigate(path)["cases"][-1]
        self.assertTrue(result["simulated"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(result["physical"], "unavailable")
        bad = deepcopy(part6)
        bad["l0_termination"]["operations"][-1]["observed"] = 0
        path.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(ValueError):
            shutdown.import_part6(path)

    def test_cli_mock_live_capture_and_denied_requests(self):
        fake = FakeADB()
        session = transport.USBSession("fake adb", runner=fake, owner_approved=True)
        with patch("adb_research.__main__.discover_adb", return_value="fake adb") as discover, \
                patch("adb_research.__main__.USBSession", return_value=session), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["measure", "THM-01"]), 2)
            self.assertEqual(main(["identify"]), 2)
            discover.assert_not_called()
            self.assertEqual(main(["--output", str(self.base), "capture", "quick", "--owner-confirm",
                                   "APPROVE KORIKI S0"]), 0)
        entries = list(self.base.iterdir())
        self.assertEqual(len(entries), 1)
        self.assertEqual(evidence.open_capture(entries[0])["state"], "complete")
