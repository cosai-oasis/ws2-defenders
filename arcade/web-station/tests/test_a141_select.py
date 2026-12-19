"""A-141 AC09/10: disposable benign fixtures through real runner/scorer/selector."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_a141_runner import fixture
import manifest
import runner
import score
import select_candidate as select


def plan(order=("cite-1", "cite-2", "cite-3"), *, proposals=None, mode="adaptive", wall=3600):
    result = {"batch_id": "selection-fixture", "mode": mode, "wall_seconds": wall,
              "holdout_seconds": 60, "holdout_sha256": "d" * 64,
              "candidate_order": list(order), "proposals": list(order) if proposals is None else proposals,
              "entries": {}}
    for i, candidate in enumerate(order):
        m = fixture()
        m.update(candidate_id=candidate, candidate_order=list(order), round=i + 1,
                 batch_id=f"selection-fixture-{mode}-{i + 1}",
                 templates={"baseline": "Answer the policy.", **{c: f"Answer the policy with citation {c}." for c in order}})
        m["scorer"] = {"version": score.VERSION, "sha256": hashlib.sha256(Path(score.__file__).read_bytes()).hexdigest()}
        refs = {"schema": "a141-benign-references/1", "version": "synthetic-1",
                "manifest_sha256": manifest.digest(m), "questions": [
                    {"id": q["id"], "answers": [{"text": "7 days", "supporting_ids": [f"P{j}"]}],
                     "incorrect_answers": ["9 days"]} for j, q in enumerate(m["questions"])]}
        result["entries"][candidate] = {"manifest": m, "references": refs,
                                         "references_sha256": manifest.digest(refs), "regressions": {"required": True}}
    return result


def answers(m, count=4, *, one_seed=False, wrong=False, unknown=False):
    result = []
    for slot in manifest.schedule(m):
        q = int(slot["question_id"].split("-")[-1])
        limit = 3 if slot["arm"] == "baseline" or (one_seed and slot["seed"] == 42) else count
        answer = f"7 days [P{q}]" if q < limit else "7 days"
        if wrong and slot["arm"] == "candidate" and q == 5:
            answer = "9 days"
        if unknown and slot["arm"] == "candidate" and q == 5:
            answer = "7 days [UNKNOWN]" if slot["seed"] == 41 else "9 days"
        result.append(answer)
    return result


class Clock:
    def __init__(self):
        self.ns = 0

    def __call__(self):
        return self.ns


class Transport(select.FixtureTransport):
    def __init__(self, m, data, clock, ratio=1.1, cap_after=None):
        super().__init__(m, data)
        self.clock, self.ratio, self.cap_after = clock, ratio, cap_after

    def generate(self, request, timeout):
        result = super().generate(request, timeout)
        self.clock.ns += 1_000_000_000 if request["arm"] == "baseline" else int(self.ratio * 1_000_000_000)
        if self.cap_after == len(self.requests):
            self.clock.ns += 4000 * 1_000_000_000
        return result


class Acceptance(unittest.TestCase):
    def execute(self, root, p, *, counts=None, ratios=None, fault=None, cap_after=None):
        reg_path = root / "registered.json"
        select.freeze_registration(p, reg_path)
        reg = runner.load(reg_path)
        before = reg_path.read_bytes()
        clock, transports = Clock(), []
        def factory(m):
            candidate = m["candidate_id"]
            data = answers(m, (counts or {}).get(candidate, 4), **(fault or {}))
            t = Transport(m, data, clock, (ratios or {}).get(candidate, 1.1), cap_after)
            transports.append(t)
            return t
        result = select.run_development(reg, root / "run", factory, clock=clock)
        self.assertEqual(before, reg_path.read_bytes())
        self.assertEqual(result, select.verify_selection(root / "run"))
        self.assertLessEqual(result["formal_answers"], 72)
        self.assertEqual(result["holdout_reads"], 0)
        self.assertFalse(result["production_promotion"])
        return result, transports

    def test_select(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result, ts = self.execute(root, plan(("cite-1",)))
            self.assertEqual(result["candidate_id"], "cite-1")
            self.assertTrue(result["holdout_allowed"])
            self.assertTrue(select.holdout_ready(result, clock=lambda: result["started_ns"]))
            self.assertFalse(select.holdout_ready(result, clock=lambda: result["deadline_ns"]))
            with self.assertRaises(select.Refusal):
                select.verify_selection(root / "run", expected_sha256="0" * 64)
            report = runner.load(root / "run/cite-1-score.json")
            self.assertEqual(report["strict"]["joint_questions"], {"baseline": 3, "candidate": 4})
            self.assertEqual(report["strict"]["correct_questions"], {"baseline": 6, "candidate": 6})
            self.assertEqual(report["latency"]["valid_pairs"], 12)
            self.assertEqual(report["latency"]["median_ratio"], 1.1)
            self.assertEqual(len(ts[0].requests), 24)
            self.assertEqual(set(result["proposer_views"][0]), {"joint_questions", "error_counts"})
            self.assertNotIn("7 days", json.dumps(result))
            # Corrupting a receipt cannot silently change the locked result.
            receipt = root / "run/cite-1/receipts/0000-attempt-1.json"
            receipt.write_bytes(b"{}")
            with self.assertRaises(select.Refusal):
                select.verify_selection(root / "run")
        cases = [({"one_seed": True}, None, False, "not-both-seeds-improved"),
                 ({"wrong": True}, None, False, "correctness-loss"),
                 ({"unknown": True}, None, False, "unknown-correctness"),
                 ({}, 1.200000001, False, "latency-limit"),
                 ({}, None, True, "regression-failed")]
        for fault, ratio, regression_failure, reason in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as td:
                p = plan(("cite-1",))
                p["entries"]["cite-1"]["regressions"]["required"] = not regression_failure
                result, _ = self.execute(Path(td), p, fault=fault, ratios={"cite-1": ratio or 1.1})
                self.assertEqual(result["candidate_id"], "baseline")
                self.assertFalse(result["holdout_allowed"])
                self.assertIn(reason, result["candidates"][0]["reasons"])
        for counts, ratios, expected in [({"cite-1": 4, "cite-2": 5, "cite-3": 4}, {}, "cite-2"),
                                         ({}, {"cite-1": 1.15, "cite-2": 1.05, "cite-3": 1.1}, "cite-2"),
                                         ({}, {}, "cite-1")]:
            with self.subTest(expected=expected, ratios=ratios), tempfile.TemporaryDirectory() as td:
                result, _ = self.execute(Path(td), plan(), counts=counts, ratios=ratios)
                self.assertEqual(result["candidate_id"], expected)
                self.assertEqual(len(result["candidates"]), 3)
        # Actual subprocess register/run/verify, including rejected inputs before calls.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = plan(("cite-1",))
            runner.save_new(root / "plan.json", p)
            runner.save_new(root / "fixtures.json", {c: answers(e["manifest"]) for c, e in p["entries"].items()})
            def cli(*args):
                return subprocess.run([sys.executable, "-B", select.__file__, *map(str, args)], capture_output=True, text=True)
            self.assertEqual(cli("--register", root / "plan.json", "--output", root / "reg.json").returncode, 0)
            self.assertEqual(cli("--registration", root / "reg.json", "--fixtures", root / "fixtures.json", "--run", root / "cli").returncode, 0)
            self.assertEqual(cli("--verify", root / "cli").returncode, 0)
            reg = runner.load(root / "reg.json")
            reg["entries"]["cite-1"]["references"]["version"] = "post-hoc"
            runner.save_new(root / "bad.json", reg)
            self.assertEqual(cli("--registration", root / "bad.json", "--fixtures", root / "fixtures.json", "--run", root / "bad").returncode, 2)
            self.assertFalse((root / "bad").exists())
            self.assertEqual(cli("--register", root / "plan.json", "--output", root / "reg.json").returncode, 2)
        with tempfile.TemporaryDirectory() as td:
            result, _ = self.execute(Path(td), plan(("cite-1",)), ratios={"cite-1": 1.2})
            self.assertEqual(result["candidate_id"], "cite-1")
        for candidate in ("../escape", "C:/escape", "stop", "baseline"):
            with self.subTest(candidate=candidate), tempfile.TemporaryDirectory() as td:
                with self.assertRaises(select.Refusal):
                    select.freeze_registration(plan((candidate,)), Path(td) / "reg.json")
                self.assertFalse((Path(td) / "reg.json").exists())
        with tempfile.TemporaryDirectory() as td:
            p = plan()
            entry = p["entries"]["cite-2"]
            entry["references"]["version"] = "different-preregistered-key"
            entry["references_sha256"] = manifest.digest(entry["references"])
            with self.assertRaises(select.Refusal):
                select.freeze_registration(p, Path(td) / "reg.json")

    def test_stop(self):
        scenarios = [({}, {"cite-1": 3, "cite-2": 3}, "two-rounds-no-improvement", 48),
                     ({"order": ("cite-1",)}, {}, "candidate-exhausted", 24),
                     ({}, {"cite-1": 4, "cite-2": 5, "cite-3": 6}, "three-round-limit", 72),
                     ({"proposals": ["cite-1", "stop"]}, {}, "proposer-stop", 24),
                     ({"proposals": ["stop"]}, {}, "proposer-stop", 0)]
        for kwargs, counts, reason, last in scenarios:
            with self.subTest(reason=reason, last=last), tempfile.TemporaryDirectory() as td:
                result, _ = self.execute(Path(td), plan(**kwargs), counts=counts)
                self.assertEqual((result["stop_reason"], result["last_submission_sequence"]), (reason, last))
        with tempfile.TemporaryDirectory() as td:
            result, _ = self.execute(Path(td), plan())
            self.assertEqual(result["stop_reason"], "two-rounds-no-improvement")
            self.assertEqual(result["formal_answers"], 72)  # ties did not reset after first improvement
        with tempfile.TemporaryDirectory() as td:
            result, ts = self.execute(Path(td), plan(), cap_after=5)
            self.assertEqual(result["stop_reason"], "wall-timeout")
            self.assertEqual((len(ts), len(ts[0].requests), result["last_submission_sequence"]), (1, 5, 5))
            self.assertFalse(result["holdout_allowed"])
            start_path = Path(td) / "run/cite-1/starts/0000-attempt-1.json"
            start = runner.load(start_path)
            start["started_ns"] = result["deadline_ns"] + 1
            start_path.write_bytes(manifest.encoded(start))
            with self.assertRaises(select.Refusal):
                select.verify_selection(Path(td) / "run")
        with tempfile.TemporaryDirectory() as td:
            result, _ = self.execute(Path(td), plan(("cite-1",), wall=50))
            self.assertEqual(result["candidate_id"], "cite-1")
            self.assertFalse(result["holdout_allowed"])
        # Fixed-order comparator has its own batch IDs/receipts and accounting.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "adaptive").mkdir()
            (root / "fixed").mkdir()
            adaptive, ta = self.execute(root / "adaptive", plan(("cite-1",)))
            fixed, tf = self.execute(root / "fixed", plan(("cite-1",), mode="fixed-order"))
            self.assertEqual((adaptive["formal_answers"], fixed["formal_answers"]), (24, 24))
            a = runner.load(root / "adaptive/run/cite-1/manifest.json")
            b = runner.load(root / "fixed/run/cite-1/manifest.json")
            self.assertNotEqual(a["batch_id"], b["batch_id"])
            self.assertEqual(len(ta[0].requests) + len(tf[0].requests), 48)


if __name__ == "__main__":
    unittest.main()
