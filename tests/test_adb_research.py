"""Offline checks for the direct ADB documentation and its reuse of V3 parsing."""

import json
from pathlib import Path
import re
import tempfile
import unittest

from tools import runtime_capture


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "adb_research"


class DirectResearchDocs(unittest.TestCase):
    def test_registry_ids_and_local_references(self):
        registry = (RESEARCH / "measurements.md").read_text(encoding="utf-8")
        ids = re.findall(r"^\| ([A-Z]{2,3}-\d{2}) \|", registry, flags=re.MULTILINE)
        self.assertCountEqual(ids, (
            "ID-01", "ID-02", "ID-03", "CPU-01", "CPU-02", "MEM-01", "MEM-02",
            "LOG-01", "STO-01", "FB-01", "DEV-01", "USB-01",
        ))
        safety = (RESEARCH / "safety-register.md").read_text(encoding="utf-8")
        safety_ids = re.findall(r"^\| SR-(\d{3}) \|", safety, flags=re.MULTILINE)
        self.assertEqual(safety_ids[:47], [f"{number:03d}" for number in range(1, 48)])
        self.assertEqual(len(safety_ids), len(set(safety_ids)))

        for doc in sorted(RESEARCH.glob("*.md")):
            text = doc.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^\s)]+)\)", text):
                if target.startswith(("https://", "#")):
                    continue
                with self.subTest(document=doc.name, target=target):
                    self.assertTrue((doc.parent / target.partition("#")[0]).is_file())


class DirectEvidenceAnalysis(unittest.TestCase):
    def test_compare_synthetic_stdout_to_historical_v3_summary(self):
        # The reference is the published physical V3 summary. These individual
        # stdout fixtures are synthetic and do not establish ADB compatibility.
        reference = json.loads((ROOT / "evidence/observations/OBS-001.json").read_text(encoding="utf-8"))
        summary = reference["summary"]
        self.assertEqual(reference["capture"]["state"], "authenticated-complete")
        self.assertEqual(runtime_capture.cpulist("0-3\r\n"), summary["cpu"]["online"])
        info = runtime_capture.cpuinfo("processor : 0\r\nCPU part : 0xc09\r\n")
        self.assertEqual(info["cpu_parts"], summary["cpu"]["cpuinfo"]["cpu_parts"])
        self.assertNotEqual(info["processors"], summary["cpu"]["cpuinfo"]["processors"])

        cmdline = runtime_capture.cmdline("console=ttyS3,115200 boot_dev=sd2\n")
        self.assertEqual(cmdline["boot_dev"], summary["cmdline"]["boot_dev"])
        self.assertIsNone(cmdline["initrd"])
        memory = runtime_capture.meminfo("MemTotal: 237548 kB\r\n")
        self.assertEqual(memory["MemTotal"], summary["memory"]["meminfo_kB"]["MemTotal"])
        self.assertNotIn("MemFree", memory)
        compatible = runtime_capture.prop_str(b"actions,gs705a\x00actions,atm7059a\x00")
        self.assertEqual(compatible, summary["device_tree"]["compatible"])

    def test_direct_files_do_not_pass_v3_archive_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = Path(tmp)
            (capture / "session.md").write_text("State: partial\n", encoding="utf-8")
            (capture / "CPU-01.online.stdout").write_bytes(b"0-3\r\n")
            (capture / "CPU-01.online.stderr").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "capture is missing capture-info.txt"):
                runtime_capture.verify(capture)
