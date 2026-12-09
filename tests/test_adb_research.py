"""Offline checks for the direct ADB documentation and its reuse of V3 parsing."""

import json
from pathlib import Path
import re
import tempfile
import unittest

from tools import runtime_capture


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research" / "adb"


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


COMPUTATIONAL = RESEARCH / "computational"


def _computational(name):
    import importlib
    import sys
    if str(COMPUTATIONAL) not in sys.path:
        sys.path.insert(0, str(COMPUTATIONAL))
    return importlib.import_module(name)


class PredictiveVerification(unittest.TestCase):
    def test_engine_separates_predictions_from_fitted_explanations(self):
        predictive = _computational("predictive")
        case = predictive.Case("toy")
        H = predictive.Hypothesis
        case.add(H("a", "candidate assumption holds", "pre-test"), candidate=True, original=True,
                 fixture=True, observable="pass", probe=0)
        case.add(H("b", "plausible alternative", "pre-test"), candidate=False, original=True,
                 fixture=False, observable="fail", probe=1)
        case.add(H("c", "written after the result", "post-observation"), candidate=False,
                 observable="fail", probe=2)
        summary = case.summary("fail")
        self.assertEqual(summary["predicted_before_test"], ["b"])
        self.assertEqual(summary["fitted_explanations"], ["c"])
        risk, = summary["pre_test_risks"]
        self.assertEqual((risk["hypothesis"], risk["differential"], risk["fixture_detects"]),
                         ("b", True, False))
        ranked = case.discriminators({"trial": ("new-physical-trial", "observable"),
                                      "probe": ("read-only-session", "probe")}, ["a", "b", "c"])
        self.assertEqual(ranked[0]["observation"], "probe")
        with self.assertRaises(ValueError):
            H("d", "bad stage", "afterwards")

    def test_tf1_register_differential_flags_unexercised_programming(self):
        tf1 = _computational("tf1_datapath")
        diff = tf1.register_differential()
        rows = {r["register"]: r for r in diff["registers"]}
        conflict = rows["0xb0260128"]["identity_conflict"]
        self.assertEqual(sorted(set(conflict.values())), ["ACP_ATTR", "ACP_ATTRIBUTE", "PAUSE"])
        self.assertFalse(rows["0xb0260128"]["fixture_asserts"])
        self.assertIn("not evidence that the original firmware never writes", diff["original_scope"])
        only = {r["register"] for r in diff["registers"] if "absent from the original" in r.get("finding", "")
                and r.get("finding", "").startswith("written by candidate")}
        self.assertEqual(only, {"0xb0238008", "0xb0260140", "0xb0260128", "0xb026011c", "0xb0260120"})
        self.assertEqual(diff["transfer_configurations"]["candidate_only"],
                         [{"opcode": 17, "width": "1-bit", "bytes": 512}])

    def test_tf1_pre_digest_checks_accept_one_written_byte(self):
        tf1 = _computational("tf1_datapath")
        result = tf1.oracle_adversarial()
        self.assertTrue(result["only byte 0 written (SCR 0x00, sector 0x00)"]["passes_all_pre_digest_checks"])
        self.assertFalse(result["all zero payloads"]["passes_all_pre_digest_checks"])

    def test_tf1_register_filter_reads_the_finished_trace(self):
        tf1 = _computational("tf1_datapath")
        state = tf1.SD + 0x08
        records = [tf1.STORE.pack(0x8000, 0x1000, 4, 0),
                   tf1.STORE.pack(0x8004, state - 4, 8, 0),
                   tf1.STORE.pack(0x8008, state + 3, 1, 0x81),
                   tf1.STORE.pack(0x800c, state + 4, 4, 17)]
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "writes.bin"
            trace.write_bytes(b"".join(records))
            report = tf1.summarize_write_trace(trace, (0xb0000000, 0xb0400000),
                                               {"checkpoint": "command-loop-entry", "sha256": "test"})
        self.assertEqual(report["write_events"], 4)
        self.assertEqual(report["mmio_write_events"], 3)
        self.assertEqual(report["control_write_events"]["SD_CMD"], 1)
        self.assertEqual([row["event"] for row in report["registers"][hex(state)]["writes"]], [2, 3])
        self.assertEqual(report["registers"][hex(tf1.DMA + 0x28)]["writes"], [])

    def test_committed_retrospective_evidence(self):
        gamepad = json.loads((COMPUTATIONAL / "evidence/gamepad-layouts.json").read_text(encoding="utf-8"))
        self.assertIn("alternate-wired/unwired-low", gamepad["summary"]["predicted_before_test"])
        self.assertTrue(all(gamepad["model_mutation"]["killed_by_scenarios"].values()))
        self.assertTrue(gamepad["model_mutation"]["reimplementation_agrees_everywhere"])
        for risk in gamepad["summary"]["pre_test_risks"]:
            self.assertFalse(risk["fixture_detects"])
        tf1 = json.loads((COMPUTATIONAL / "evidence/tf1-datapath.json").read_text(encoding="utf-8"))
        self.assertNotIn("correct-transfer", tf1["summary"]["open"])
        self.assertEqual(tf1["summary"]["discriminators"][0]["cost"], "existing-evidence")
        self.assertEqual(tf1["summary"]["discriminators"][0]["expected_remaining"], 1.0)
        dec6 = tf1["dec6_photograph"]
        self.assertEqual(dec6["sweep"]["hits"], ["id prefix 128 scr-then-zero"])
        self.assertTrue(dec6["explanation"]["reproduces_digest"])
        self.assertTrue(dec6["explanation"]["stage"].startswith("post-observation"))
        sequence = tf1["uboot_transfer_sequence"]
        self.assertIn("CMD16 tm1", sequence["commands_between_scr_and_first_block_read"])
        self.assertEqual(sequence["tf1_candidate_between_scr_and_cmd17"], [])

    def test_tf1_parameter_sweep_finds_planted_residue(self):
        import hashlib
        import random
        tf1 = _computational("tf1_datapath")
        rng = random.Random(6)
        region = bytes(rng.randrange(256) for _ in range(16 * 512))
        sector = region[7 * 512:8 * 512]
        scr = bytes.fromhex("0285808300000000")
        planted = hashlib.sha256(scr + bytes(120) + sector[:384]).hexdigest()
        self.assertEqual(tf1.sweep(sector, region, scr, planted)["hits"], ["id prefix 128 scr-then-zero"])
        self.assertEqual(tf1.sweep(sector, region, scr, "0" * 64)["hits"], [])

    @unittest.skipUnless(__import__("os").environ.get("ATM7039S_KORIKI_GAMEPAD_KO"),
                         "set ATM7039S_KORIKI_GAMEPAD_KO to the pinned Koriki gpio_keys_polled.ko")
    def test_execute_original_koriki_poll(self):
        import os
        gamepad = _computational("gamepad_layouts")
        poll = gamepad.KorikiPoll(Path(os.environ["ATM7039S_KORIKI_GAMEPAD_KO"]).read_bytes())
        _, table = gamepad.run_case(poll)
        committed = json.loads((COMPUTATIONAL / "evidence/gamepad-layouts.json").read_text(encoding="utf-8"))
        self.assertEqual(table, committed["scenarios"])


class OperatorActivity(unittest.TestCase):
    def test_long_runs_report_stage_heartbeat_and_end_state(self):
        import io
        activity = _computational("activity").activity
        out = io.StringIO()
        with activity("replay", interval=0.01, stream=out, detail=lambda: "3 writes"):
            import time
            time.sleep(0.05)
        text = out.getvalue()
        self.assertTrue(text.startswith("replay ..."))
        self.assertRegex(text, r"still running: replay \(\d+s elapsed; 3 writes\)")
        self.assertIn("DONE: replay in", text)
        failed = io.StringIO()
        with self.assertRaises(ValueError):
            with activity("replay", interval=10, stream=failed):
                raise ValueError("stop")
        self.assertIn("FAILED: replay after", failed.getvalue())
