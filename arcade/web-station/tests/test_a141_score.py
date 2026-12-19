"""AC07/08: staff CLI on disposable runner receipts, with hand-checkable answers."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from statistics import median

from test_a141_runner import fixture
import manifest
import runner

TOOL = Path(__file__).resolve().parents[1] / "tools" / "paired-policy-eval" / "local_pilot"


class Acceptance(unittest.TestCase):
    def prepare(self, root, answers=None, times=None, phase="development"):
        m = fixture()
        m["phase"] = phase
        m["scorer"] = {"version": "a141-score/1", "sha256": hashlib.sha256((TOOL / "score.py").read_bytes()).hexdigest()}
        for q in m["questions"]:
            q["fragments"].append({"id": "OTHER", "text": "The cafeteria opens at noon."})
        m["corpus_sha256"] = manifest.digest([q["fragments"] for q in m["questions"]])
        class Clock:
            n = 0
            def __call__(self):
                return self.n
        clock = Clock()
        class Transport(runner.FakeTransport):
            def generate(self, request, budget):
                result = super().generate(request, budget)
                i = request["slot_index"]
                result["answer"] = (answers or {}).get(i, f"7 days [P{i // 4}]")
                clock.n += (times or {}).get(i, 1_000_000_000)
                return result
        run = root / "run"
        runner.run(m, run, Transport(m), clock=clock)
        refs = {"schema": "a141-benign-references/1", "version": "synthetic-v1",
                "manifest_sha256": manifest.digest(m),
                "questions": [{"id": q["id"], "answers": [{"text": "7 days", "supporting_ids": [f"P{i}"]}],
                               "incorrect_answers": ["9 days"]} for i, q in enumerate(m["questions"])]}
        reference = root / "references.json"
        reference.write_bytes(manifest.encoded(refs))
        return run, reference

    def cli(self, root, run, reference, suffix="", extra=(), expected=0):
        output = root / f"report{suffix}.json"
        packet = root / f"review{suffix}.json"
        key = root / "review.key"
        if not key.exists():
            key.write_bytes(b"k" * 32)
        command = [sys.executable, "-B", str(TOOL / "score.py"), "--run", str(run),
                   "--references", str(reference), "--output", str(output), "--review-packet", str(packet),
                   "--review-key", str(key), *extra]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected:
            return result
        self.assertNotIn("7 days", result.stdout)
        return json.loads(output.read_text()), json.loads(packet.read_text())

    def test_citations(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Both arms receive each case, making arm-specific leniency detectable.
            cases = ["7 days [P0]", "9 days [P1]", "7 days 【 P2 】", "7 days [P33]",
                     "7 days [OTHER]", "Normally one week [P5]"]
            answers = {i: cases[i // 4] for i in range(24)}
            run, ref = self.prepare(root, answers)
            before = {str(p): p.read_bytes() for p in run.rglob("*.json")}
            report, packet = self.cli(root, run, ref)
            self.assertEqual(before, {str(p): p.read_bytes() for p in run.rglob("*.json")})
            rows = report["decisions"]
            self.assertTrue(rows[0]["correct"] and rows[0]["strict_joint"])
            self.assertFalse(rows[4]["correct"])
            self.assertFalse(rows[8]["strict_format"])
            self.assertTrue(rows[8]["normalized_joint"])
            self.assertTrue(rows[12]["id_typo"])
            self.assertFalse(rows[12]["normalized_joint"])
            self.assertFalse(rows[16]["support"])
            self.assertFalse(rows[16]["normalized_joint"])
            self.assertIsNone(rows[20]["correct"])
            for i in range(0, 24, 4):
                for row in rows[i:i + 4]:
                    self.assertEqual(row["normalized_joint"], rows[i]["normalized_joint"])
            self.assertEqual(report["strict"]["joint_questions"], {"baseline": 1, "candidate": 1})
            self.assertEqual(report["normalized"]["joint_questions"], {"baseline": 2, "candidate": 2})
            self.assertEqual(len(packet["items"]), 8)
            self.assertNotIn("7 days", json.dumps(report))
            self.assertNotIn("Normally", json.dumps(report))
            self.assertNotIn("dev-", json.dumps(report))
            self.assertNotIn("baseline", json.dumps(packet))
            self.assertNotIn("candidate", json.dumps(packet))
            self.assertNotIn("sample_id", json.dumps(packet))
            self.assertFalse({x["sample_id"] for x in rows} & {x["review_id"] for x in packet["items"]})
            self.assertEqual({x["answer"] for x in packet["items"]}, {cases[3], cases[5]})
            adjudication = {"schema": "a141-adjudication/1", "source_report_sha256": manifest.digest(report),
                            "reviewer": "synthetic-blind-reviewer", "decisions": [
                                {"review_id": x["review_id"], "correct": True, "support": x["answer"] != cases[3]} for x in packet["items"]]}
            revision = root / "adjudication.json"
            revision.write_bytes(manifest.encoded(adjudication))
            revised, _ = self.cli(root, run, ref, "-revised", ["--adjudication", str(revision)])
            self.assertEqual(revised["parent_sha256"], manifest.digest(report))
            self.assertEqual(revised["strict"]["joint_questions"]["candidate"], 2)
            self.assertEqual(json.loads((root / "report.json").read_text()), report)
            self.assertEqual(before, {str(p): p.read_bytes() for p in run.rglob("*.json")})
            partial = copy.deepcopy(adjudication)
            partial["decisions"] = partial["decisions"][:1]
            partial_path = root / "partial.json"
            partial_path.write_bytes(manifest.encoded(partial))
            partial_report, remaining = self.cli(root, run, ref, "-partial", ["--adjudication", str(partial_path)])
            self.assertEqual(remaining["source_report_sha256"], manifest.digest(report))
            self.assertEqual(len(remaining["items"]), 7)
            self.assertEqual(partial_report["parent_sha256"], manifest.digest(report))
            # Repaired brackets cannot rescue an unsupported answer.
            run2, ref2 = self.prepare(root / "second", {0: "7 days 【 OTHER 】"})
            report2, _ = self.cli(root, run2, ref2, "-unsupported")
            self.assertTrue(report2["decisions"][0]["normalized_format"])
            self.assertFalse(report2["decisions"][0]["normalized_joint"])
            run3, ref3 = self.prepare(root / "third", {0: "7 days [or 9 days] [P0]", 1: "7 days ［ P0 ］"})
            report3, packet3 = self.cli(root, run3, ref3, "-brackets")
            self.assertIsNone(report3["decisions"][0]["correct"])
            self.assertEqual(report3["strict"]["correct_questions"]["baseline"], 5)
            self.assertTrue(report3["decisions"][1]["normalized_joint"])
            self.assertFalse(report3["decisions"][1]["strict_joint"])
            run4, ref4 = self.prepare(root / "fourth", {0: "7 [business] days [P0]", 1: "[not] 9 days [P0]"})
            report4, packet4 = self.cli(root, run4, ref4, "-single-word")
            self.assertIsNone(report4["decisions"][0]["correct"])
            self.assertIsNone(report4["decisions"][1]["correct"])
            self.assertEqual(len(packet4["items"]), 2)
            self.assertFalse(report4["decisions"][0]["support"])
            self.cli(root, run3, ref3, "-brackets", expected=2)
            (run3 / ".running").mkdir()
            self.cli(root, run3, ref3, "-running", expected=2)
            import score
            self.assertEqual(score.score_run(run, runner.load(ref)), report)
            with self.assertRaises(manifest.Refusal):
                score.score_run(run, runner.load(ref), adjudication=adjudication)
            with self.assertRaises(manifest.Refusal):
                score.score_run(run, runner.load(ref), adjudication=adjudication, review_key=b"z" * 32)
            invalid_support = {"schema": "a141-adjudication/1", "source_report_sha256": manifest.digest(report3),
                               "reviewer": "synthetic-reviewer", "decisions": [
                                   {"review_id": packet3["items"][0]["review_id"], "correct": True, "support": True}]}
            (run3 / ".running").rmdir()
            with self.assertRaises(manifest.Refusal):
                score.score_run(run3, runner.load(ref3), adjudication=invalid_support, review_key=(root / "review.key").read_bytes())
            bad = copy.deepcopy(adjudication)
            bad["source_report_sha256"] = "0" * 64
            with self.assertRaises(manifest.Refusal):
                score.score_run(run, runner.load(ref), adjudication=bad, review_key=(root / "review.key").read_bytes())
            for decisions in ([adjudication["decisions"][0]] * 2,
                              [{"review_id": "0" * 64, "correct": True, "support": True}]):
                bad = {**adjudication, "decisions": decisions}
                with self.assertRaises(manifest.Refusal):
                    score.score_run(run, runner.load(ref), adjudication=bad, review_key=(root / "review.key").read_bytes())
            refs = runner.load(ref)
            refs["questions"][0]["answers"][0]["supporting_ids"] = ["MISSING"]
            with self.assertRaises(manifest.Refusal):
                score.score_run(run, refs)
            wrongrefs = runner.load(ref)
            wrongrefs["manifest_sha256"] = "0" * 64
            wrongref_path = root / "wrong-reference-binding.json"
            wrongref_path.write_bytes(manifest.encoded(wrongrefs))
            self.cli(root, run, wrongref_path, "-wrong-reference", expected=2)
            wrongm = runner.load(run / "manifest.json")
            wrongm["scorer"]["sha256"] = "e" * 64
            wrongrun = root / "wrong-scorer"
            runner.run(wrongm, wrongrun, runner.FakeTransport(wrongm))
            wrongrefs["manifest_sha256"] = manifest.digest(wrongm)
            wrongref_path.write_bytes(manifest.encoded(wrongrefs))
            self.cli(root, wrongrun, wrongref_path, "-wrong-scorer", expected=2)

    def test_pairs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # q0 both, q1 baseline only, q2 candidate only, q3 neither,
            # q4 pending, q5 one candidate seed wrong: candidate must fail.
            answers = {5: "9 days [P1]", 6: "9 days [P1]", 8: "9 days [P2]", 11: "9 days [P2]",
                       12: "9 days [P3]", 13: "9 days [P3]", 14: "9 days [P3]", 15: "9 days [P3]",
                       16: "Maybe [P4]", 17: "Maybe [P4]", 18: "Maybe [P4]", 19: "Maybe [P4]",
                       22: "9 days [P5]"}
            run, refs = self.prepare(root, answers)
            report, _ = self.cli(root, run, refs)
            self.assertEqual(report["strict"]["cells"], {"both_pass": 1, "baseline_only": 2,
                             "candidate_only": 1, "both_fail": 1, "pending": 1})
            self.assertEqual(report["strict"]["correct_questions"], {"baseline": 3, "candidate": 2})
            self.assertEqual(report["strict"]["net_joint_gain"], -1)
            self.assertEqual(report["question_denominator"], 6)
            self.assertTrue(report["formal"])
            self.assertEqual(report["phase"], "development")
            warm, warmrefs = self.prepare(root / "warmup", phase="warmup")
            warmreport, _ = self.cli(root, warm, warmrefs, "-warmup")
            self.assertFalse(warmreport["formal"])
            self.assertEqual(warmreport["phase"], "warmup")
            interrupted = root / "unreconciled"
            interrupted_m = runner.load(run / "manifest.json")
            with self.assertRaises(runner.Interrupted):
                runner.run(interrupted_m, interrupted, runner.FakeTransport(interrupted_m), interrupt="after_start")
            self.cli(root, interrupted, refs, "-unreconciled", expected=2)
            # Twelve pairs: 8 ratios of 2 and 4 ratios of .1. Median=2;
            # ratio of arm medians is 1 (10 / 10), intentionally different.
            times = {}
            slots = manifest.schedule(runner.load(run / "manifest.json"))
            for pair in range(12):
                a, b = slots[pair * 2:pair * 2 + 2]
                baseline = (1, 10, 100)[pair % 3]
                candidate = (2, 20, 10)[pair % 3]
                for slot in (a, b):
                    times[slot["slot_index"]] = (baseline if slot["arm"] == "baseline" else candidate) * 1_000_000_000
            second = root / "timing"
            run2, refs2 = self.prepare(second, times=times)
            report2, _ = self.cli(root, run2, refs2, "-times")
            self.assertEqual(report2["latency"]["median_ratio"], 2)
            self.assertEqual(report2["latency"]["valid_pairs"], 12)
            arm_times = {arm: [times[slot["slot_index"]] for slot in slots if slot["arm"] == arm]
                         for arm in ("baseline", "candidate")}
            self.assertEqual(median(arm_times["candidate"]) / median(arm_times["baseline"]), 1)
            # Missing primary, unknown timing, zero baseline, timeout, and later retry.
            for folder in ("receipts", "responses", "starts"):
                (run2 / folder / "0000-attempt-1.json").unlink()
            for index, status, elapsed in ((4, "unknown", None), (8, "ok", 0), (12, "timeout", 180_000_000_001)):
                for folder in ("responses", "receipts"):
                    path = run2 / folder / f"{index:04d}-attempt-1.json"
                    value = runner.load(path)
                    value.update(status=status, elapsed_ns=elapsed, ended_ns=None if elapsed is None else value["started_ns"] + elapsed)
                    if status != "ok":
                        value["answer"] = ""
                        value["evidence_sha256"] = hashlib.sha256(b"").hexdigest()
                    path.write_bytes(manifest.encoded(value))
            # A successful retry must never replace the original timeout.
            value = runner.load(run2 / "receipts" / "0012-attempt-1.json")
            value.update(attempt=2, status="ok", answer="7 days [P3]", elapsed_ns=1)
            value["ended_ns"] = value["started_ns"] + 1
            value["evidence_sha256"] = hashlib.sha256(value["answer"].encode()).hexdigest()
            for folder in ("responses", "receipts"):
                (run2 / folder / "0012-attempt-2.json").write_bytes(manifest.encoded(value))
            start = runner.load(run2 / "starts" / "0012-attempt-1.json")
            start["attempt"] = 2
            (run2 / "starts" / "0012-attempt-2.json").write_bytes(manifest.encoded(start))
            gaps, _ = self.cli(root, run2, refs2, "-gaps")
            self.assertEqual(gaps["latency"]["planned_pairs"], 12)
            self.assertEqual(gaps["latency"]["valid_pairs"], 8)
            self.assertEqual(gaps["coverage"]["complete_pairs"], 11)
            self.assertEqual(gaps["coverage"]["missing_primary"], 1)
            self.assertEqual(gaps["coverage"]["unknown"], {"baseline": 1, "candidate": 0})
            self.assertEqual(gaps["coverage"]["timeouts"], {"baseline": 1, "candidate": 0})
            self.assertEqual(gaps["coverage"]["retry_attempts"], 1)
            self.assertEqual(gaps["strict"]["joint_questions"]["baseline"], 3)
            self.assertFalse(gaps["decisions"][4]["correct"])
            self.assertEqual(gaps["coverage"]["missing_by_arm"], {"baseline": 1, "candidate": 0})
            # Receipt corruption and reuse of output files are fail-closed.
            path = run2 / "receipts" / "0001-attempt-1.json"
            value = runner.load(path)
            value["answer"] = "tampered"
            path.write_bytes(manifest.encoded(value))
            self.cli(root, run2, refs2, "-corrupt", expected=2)
            path.write_text("[]", encoding="utf-8")
            self.cli(root, run2, refs2, "-receipt-list", expected=2)
            path.write_bytes((run2 / "responses" / path.name).read_bytes())
            (run2 / "starts" / path.name).write_text("[]", encoding="utf-8")
            self.cli(root, run2, refs2, "-start-list", expected=2)


if __name__ == "__main__":
    unittest.main()
