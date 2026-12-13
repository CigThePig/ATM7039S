# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""PR #16 part 2: the suite's RTC, CPU and export diagnostics, run from the real suite.c code.

linux/part3/native/tests/suite_selftest.c compiles suite.c with a small entry point; it runs
under qemu-arm (user mode) against synthetic sysfs trees, with every /sys/ path redirected so
the host's /sys is never read. Covered: RTC enumeration when the PMIC RTC is not rtc0, the
OBS-014 state (registered without class attributes), probe and registration failures, time
progression with positive and negative controls; the four-CPU prerequisite and BLOCKED result
(OBS-015 state), the per-CPU startup report on the CPUs page; and the JSON writer on every byte
value. Needs clang, qemu-arm and a native build tree (ATM7039S_SUITE_OUTPUT, default
build/native) for the nolibc and ARM UAPI headers; otherwise the tests are skipped.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import linux_build as lb  # noqa: E402

BUILD = Path(os.environ.get("ATM7039S_SUITE_OUTPUT", ROOT / "build/native"))
NATIVE = ROOT / "linux/part3/native"
PMIC = "sys/firmware/devicetree/base/soc/i2c@b0174000/pmic@65"
PLATFORM = "sys/bus/platform/devices"
HEADERS = BUILD / "kernel-periph/usr/include"
ORACLE_HEADER = BUILD / "init-l0-periph/suite-oracle.h"


def available():
    return (shutil.which("clang") and shutil.which("qemu-arm") and
            (BUILD / "linux-src/tools/include/nolibc").is_dir() and HEADERS.is_dir() and ORACLE_HEADER.is_file())


@unittest.skipUnless(available(), "needs clang, qemu-arm and a native build tree")
class SuiteDiagnostics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = Path(tempfile.mkdtemp(prefix="suite-selftest-"))
        shutil.copyfile(ORACLE_HEADER, cls.work / "suite-oracle.h")
        cls.binary = cls.work / "selftest"
        subprocess.run(["clang", *lb.load_lock()["init_cflags"], "-Wno-unused-function",
                        '-DATM_BUILD_ID="selftest"', '-DATM_SUITE_PROFILE="L0-PERIPH"', "-DATM_GRAPHICAL",
                        "-DATM_INTERACTIVE", "-DATM_GAMEPAD", "-isystem", BUILD / "linux-src/tools/include/nolibc",
                        "-isystem", HEADERS, "-isystem", ROOT / "linux/part3/input/nolibc-compat", "-I", cls.work,
                        "-o", cls.binary, NATIVE / "tests/suite_selftest.c"], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sysfs-", dir=self.work))

    def put(self, path, text=None):
        target = self.root / path
        if text is None:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    def run_test(self, which):
        out = subprocess.run(["qemu-arm", str(self.binary), which, str(self.root)], capture_output=True,
                             text=True, timeout=60, check=True).stdout
        status, _, text = out.partition("\n")
        return status.removeprefix("STATUS "), text

    # ---- RTC (OBS-014) ----
    def pmic_rtc(self, index=0, attributes=True, epoch="1796000000", date="2026-12-10"):
        self.put(PMIC)
        self.put(f"{PLATFORM}/atc2603c-rtc/driver", "")
        self.put(f"sys/class/rtc/rtc{index}")
        self.put(f"{PLATFORM}/atc2603c-rtc/rtc/rtc{index}")
        if attributes:
            base = f"{PLATFORM}/atc2603c-rtc/rtc/rtc{index}"
            self.put(f"{base}/name", "rtc-atc2603c atc2603c-rtc\n")
            self.put(f"{base}/rtc_ctl", "0x8a63\n")
            self.put(f"{base}/date", date + "\n")
            self.put(f"{base}/time", "12:00:00\n")
            if epoch is not None:
                self.put(f"{base}/since_epoch", epoch + "\n")
        return self.root / f"{PLATFORM}/atc2603c-rtc/rtc/rtc{index}"

    def test_rtc_not_applicable_without_the_pmic(self):
        self.assertEqual(self.run_test("rtc")[0], "N/A")

    def test_rtc_driver_not_bound(self):
        self.put(PMIC)
        status, text = self.run_test("rtc")
        self.assertEqual(status, "FAIL")
        self.assertIn("driver atc2603c-rtc NOT BOUND", text)
        self.assertIn("ATC2603C MFD core not bound (prerequisite)", text)
        self.assertIn("no PMIC RTC device", text)

    def test_rtc_bound_but_not_registered(self):
        self.put(PMIC)
        self.put(f"{PLATFORM}/atc2603c-rtc/driver", "")
        self.put("sys/class/rtc/rtc0")  # another RTC only
        status, text = self.run_test("rtc")
        self.assertEqual(status, "FAIL")
        self.assertIn("rtc0 is another RTC", text)
        self.assertIn("PMIC RTC bound but not registered", text)

    def test_rtc_registered_without_class_attributes_is_the_obs014_state(self):
        self.pmic_rtc(attributes=False)
        status, text = self.run_test("rtc")
        self.assertEqual(status, "INCONCLUSIVE")
        self.assertIn("no class attributes (kernel lacks RTC_INTF_SYSFS)", text)

    def test_rtc_found_when_it_is_not_rtc0(self):
        self.put("sys/class/rtc/rtc0")
        self.put("sys/class/rtc/rtc0/name", "pl031\n")
        self.pmic_rtc(index=1, epoch=None)
        status, text = self.run_test("rtc")
        self.assertEqual(status, "INCONCLUSIVE")  # no since_epoch: no valid time
        self.assertIn("rtc0 is another RTC\nrtc1 is the PMIC RTC", text)
        self.assertIn("rtc-atc2603c", text)
        self.assertNotIn("pl031", text)

    def test_rtc_that_does_not_advance_fails(self):
        self.pmic_rtc()
        status, text = self.run_test("rtc")
        self.assertEqual(status, "FAIL")
        self.assertIn("did not advance", text)
        self.assertIn("RTC_CTL 0x8a63", text)

    def ticking(self, directory, start):
        stop = threading.Event()

        def tick():
            began = time.monotonic()
            while not stop.wait(0.1):
                (directory / "since_epoch").write_text(f"{start + int(time.monotonic() - began)}\n")
        thread = threading.Thread(target=tick)
        thread.start()
        self.addCleanup(lambda: (stop.set(), thread.join()))

    def test_rtc_that_advances_passes(self):
        self.ticking(self.pmic_rtc(index=2), 1796000000)
        status, text = self.run_test("rtc")
        self.assertEqual(status, "PASS", text)
        self.assertIn("2026-12-10 12:00:00", text)

    def test_rtc_that_advances_from_an_unset_date_is_partial(self):
        self.ticking(self.pmic_rtc(epoch="946684800", date="2000-01-01"), 946684800)
        status, text = self.run_test("rtc")
        self.assertEqual(status, "PARTIAL", text)
        self.assertIn("date before 2010", text)

    # ---- SMP prerequisites (OBS-015) ----
    def cpus(self, possible, online, report=None):
        self.put("sys/devices/system/cpu/possible", possible + "\n")
        self.put("sys/devices/system/cpu/online", online + "\n")
        if report is not None:
            self.put("sys/kernel/atm7039s_smp/report", report)

    def test_dependent_tests_are_blocked_when_secondaries_are_missing(self):
        self.cpus("0-3", "0")
        status, text = self.run_test("blocked")
        self.assertEqual(status, "BLOCKED")
        self.assertIn("CPUs online 0, needs 0-3", text)
        self.assertIn("prerequisite: test cpus", text)

    def test_dependent_tests_run_with_four_cpus(self):
        self.cpus("0-3", "0-3")
        self.assertEqual(self.run_test("blocked")[0], "PASS")

    def test_partial_startup_is_still_blocked(self):
        self.cpus("0-3", "0-1")
        self.assertEqual(self.run_test("blocked")[0], "BLOCKED")

    def test_cpus_page_shows_the_kernel_startup_report(self):
        report = ("prepare=ready scu ctrl=0x0 config=0x5503 power=0x3030000 devrst1=0xffefffff\n"
                  "cpu1 stage=no-entry result=-110 online=0 mailbox=0x0/0x2222 flag_class=rom-wfe-mark\n")
        self.cpus("0-3", "0", report)
        status, text = self.run_test("cpus")
        self.assertEqual(status, "FAIL")
        self.assertIn("possible 4 online 0\n" + report, text)
        self.assertIn("not all secondary CPUs started", text)

    def test_cpu0_only_profile_is_not_applicable(self):
        self.cpus("0", "0")
        self.assertEqual(self.run_test("cpus")[0], "N/A")

    # ---- Local timer and IPI test parsers (PR #17, OBS-017) ----
    def test_timer_view_reads_the_local_timer_rate_and_ipi_columns(self):
        # Shaped like kernel/time/timer_list.c: a broadcast device first, then the per-CPU TWD.
        self.put("proc/timer_list",
                 "now at 1 nsecs\n\ncpu: 0\n  .last_jiffies   : 4294938529\njiffies: 4294938530\n\n"
                 "Tick Device: mode:     1\nBroadcast device\nClock Event Device: owl_tick\n"
                 " max_delta_ns:   1\n mult:           103079215\n shift:          32\n\n"
                 "Tick Device: mode:     1\nPer CPU device: 0\nClock Event Device: local_timer\n"
                 " max_delta_ns:   1\n mult:           322122547\n shift:          32\n")
        self.put("proc/interrupts",
                 "           CPU0       CPU1       CPU2       CPU3\n"
                 " 16:       1203        987       1100        940     GIC-0  29 Edge      twd\n"
                 "IPI2:        310        420        515        612  Rescheduling interrupts\n"
                 "IPI3:         17         28         39         41  Function call interrupts\n")
        status, text = self.run_test("timer")
        self.assertEqual(status, "PASS", text)
        self.assertIn("rate_hz 75000000\njiffies 4294938530\n", text)
        self.assertIn("cpu 1203 310 17\ncpu 987 420 28\ncpu 1100 515 39\ncpu 940 612 41\n", text)

    def test_timer_view_without_a_local_timer(self):
        self.put("proc/timer_list", "now at 1 nsecs\n")
        self.put("proc/interrupts", "           CPU0\n")
        status, text = self.run_test("timer")
        self.assertEqual(status, "INCONCLUSIVE")
        self.assertIn("rate_hz 0\njiffies 0\n", text)

    # ---- Structured export ----
    def test_json_export_carries_every_byte(self):
        out = subprocess.run(["qemu-arm", str(self.binary), "json", str(self.root)], capture_output=True,
                             timeout=60, check=True).stdout
        record = json.loads(out)
        self.assertEqual((record["id"], record["status"], record["runs"], record["summary"]),
                         ("drivers", "BLOCKED", 3, "summary line"))
        raw = "\n".join(record["lines"]).encode("latin-1")
        self.assertEqual(raw, bytes(range(1, 256)))


if __name__ == "__main__":
    unittest.main()
