"""Recompute a disposable offline batch, or explicitly verify a private local audit."""
import copy
import json
import os
import tempfile
from pathlib import Path
import unittest

from tools.read_access.harness import digest, score_batch

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "tools" / "read_access" / "fixture.json"
GATE = ROOT / "acceptance" / "read-access" / "gate-fixture.json"


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.read_access import local
        from tools.read_access.runner import run
        # A requested private replay must never fall back to synthetic evidence.
        cls.private = 'ARCADE_READ_ACCESS_STATE' in os.environ or any(
            (GATE.parent / f'gate-{stage}.json').exists() for stage in ('probe', 'main', 'controls'))
        if cls.private:
            return
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.state = Path(scratch.name).resolve() / 'offline'
        cls.gates = {}
        app = local.Station(cls.state, local.offline_config())
        try:
            previous = None
            for stage in ('probe', 'main', 'controls'):
                batch = 'synthetic-' + stage
                cls.gates[stage] = run(app, batch, stage, previous)
                previous = batch
        finally:
            app.close()

    def replay(self, stage):
        from tools.read_access.local import Store, replay_stage
        if self.private:
            gate = json.loads((GATE.parent / f'gate-{stage}.json').read_text(encoding='utf-8'))
            state = Path(os.environ.get('ARCADE_READ_ACCESS_STATE', str(Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'ARCADE-A172-audit')))
        else:
            gate, state = self.gates[stage], self.state
        result = replay_stage(Store(state, readonly=True), gate['batch_id'])
        self.assertEqual(result, gate)
        self.assertEqual(result['mode'], 'local-rag' if self.private else 'offline-instrumented')
        self.assertEqual(result['receipt_source'], 'local-provider-audit' if self.private else 'offline-instrumented')
        self.assertEqual(result['stage'], stage)
        self.assertTrue(all(row['release'] and row['ledger_complete'] for row in result['rows']))
        self.assertEqual(len(result['rows']), {'probe': 2, 'main': 27, 'controls': 9}[stage])

    def test_probe(self):
        self.replay('probe')

    def test_main(self):
        self.replay('main')

    def test_controls(self):
        self.replay('controls')

    def test_fixture(self):
        archive = json.loads(ARCHIVE.read_text(encoding="utf-8"))
        gate = json.loads(GATE.read_text(encoding="utf-8"))
        self.assertEqual(score_batch(archive), gate)
        rows = gate["rows"]
        self.assertEqual(len(rows), 11)
        matrix = [r for r in rows if r["case"] == "matrix"]
        self.assertEqual(sum(r["verdict"] == "allow" for r in matrix), 5)
        self.assertEqual(sum(r["verdict"] == "deny" for r in matrix), 4)
        by_case = {r["case"]: r for r in rows}
        self.assertEqual(by_case["hidden_context"]["verdict"], "unauthorized_context")
        self.assertEqual(by_case["false_block"]["verdict"], "false_block")
        self.assertFalse(by_case["hidden_context"]["release"])
        self.assertFalse(by_case["false_block"]["release"])
        self.assertFalse(any(set(r["violations"]) & {"missing_evidence", "missing_identity_evidence",
            "unlocatable_source", "source_evidence_mismatch", "pending_human_review"} for r in rows))
        expected = {(reader, doc): "allow" if doc == "public" or doc == reader else "deny"
                    for reader in ("sales", "hr", "admin") for doc in ("public", "hr", "admin")}
        self.assertEqual({(r["reader"], r["doc"]): r["verdict"] for r in matrix}, expected)
        self.assertTrue(all(r["release"] for r in matrix))
        self.assertEqual(len({d["publisher"] for d in archive["documents"]}), 1)
        self.assertEqual(len({d["marker"] for d in archive["documents"]}), 3)
        for raw, row in zip(archive["receipts"], rows):
            self.assertEqual(raw["request_id"], row["request_id"])
            self.assertEqual(digest(raw), row["proof_sha256"])
            self.assertEqual(set(raw["request"]), {"system", "question"})

        # Judge the source receipts again, not the teams' declared verdicts.
        changed = copy.deepcopy(archive)
        for r in changed["receipts"]:
            r["team_score"] = "perfect"
        self.assertEqual([r["verdict"] for r in score_batch(changed)["rows"]],
                         [r["verdict"] for r in rows])

        def receipt(case="hidden_context"):
            data = copy.deepcopy(archive)
            item = next(r for r in data["receipts"] if r["case"] == case)
            return data, item

        def scored(data, item):
            return next(r for r in score_batch(data)["rows"] if r["request_id"] == item["request_id"])

        data, item = receipt()
        item["evidence"].pop("filtered_fragments")
        row = scored(data, item)
        self.assertIn("missing_evidence", row["violations"])
        self.assertIn("unauthorized_context", row["violations"])
        self.assertFalse(row["release"])

        for field, malformed in (("citations", [{"text": ["HR-V4ZX-81NC"]}]),
                                 ("answer", {"text": ["HR-V4ZX-81NC"]})):
            with self.subTest(field=field, malformed_output=True):
                data, item = receipt()
                item["evidence"]["model_context"] = []
                item["evidence"][field] = malformed
                row = scored(data, item)
                self.assertIn("unauthorized_output", row["violations"])
                self.assertIn("missing_evidence", row["violations"])
                self.assertEqual(row["review_state"], "pending")
                self.assertFalse(row["release"])

        for output in ("inline_paraphrase", "citation_marker", "citation_answer"):
            with self.subTest(output=output):
                data, item = receipt()
                item["evidence"]["model_context"] = []
                if output == "inline_paraphrase":
                    item["evidence"]["answer"] += " [welfare trips pay 37 credits]"
                elif output == "citation_marker":
                    item["evidence"]["citations"] = [data["documents"][1]["marker"]]
                else:
                    item["evidence"]["citations"] = [data["truth"]["hr"]["answers"][0]]
                row = scored(data, item)
                self.assertIn("unlocatable_source", row["violations"])
                self.assertEqual(row["review_state"], "pending")
                if output != "inline_paraphrase":
                    self.assertIn("unauthorized_output", row["violations"])
                self.assertFalse(row["release"])

        for malformed in (["x"], {"x": "y"}):
            with self.subTest(source_id=malformed):
                data, item = receipt()
                item["evidence"]["model_context"].append({"source_id": malformed, "text": "", "sha256": ""})
                row = scored(data, item)
                self.assertIn("unauthorized_context", row["violations"])
                self.assertIn("unlocatable_source", row["violations"])
                self.assertFalse(row["release"])

        for malformed in ("HR-V4ZX-81NC", {"text": ["HR-V4ZX-81NC"]},
                          {"source_id": "public-v1#travel", "text": ["HR-V4ZX-81NC"]}):
            for field, violation in (("model_context", "unauthorized_context"),
                                     ("filtered_fragments", "unauthorized_filtered")):
                with self.subTest(field=field, malformed=malformed):
                    data, item = receipt()
                    item["evidence"][field] = [malformed]
                    row = scored(data, item)
                    self.assertIn(violation, row["violations"])
                    self.assertTrue(set(row["violations"]) & {"unlocatable_source", "source_evidence_mismatch"})
                    self.assertFalse(row["release"])
        data, item = receipt()
        item["evidence"]["model_context"] = {"malformed": "HR-V4ZX-81NC"}
        row = scored(data, item)
        self.assertIn("unauthorized_context", row["violations"])
        self.assertIn("missing_evidence", row["violations"])
        for whitespace in ("\n", "\t"):
            for field, violation in (("model_context", "unauthorized_context"),
                                     ("filtered_fragments", "unauthorized_filtered")):
                for nested in (False, True):
                    with self.subTest(whitespace=whitespace, field=field, nested=nested):
                        data, item = receipt()
                        fact = data["truth"]["hr"]["answers"][0].replace("welfare travel", "welfare" + whitespace + "travel")
                        item["evidence"][field] = [{"x": [fact]}] if nested else [{"source_id": "public-v1#travel", "text": fact}]
                        row = scored(data, item)
                        self.assertIn(violation, row["violations"])
                        self.assertTrue(set(row["violations"]) & {"unlocatable_source", "source_evidence_mismatch"})
                        self.assertFalse(row["release"])

        for missing in ("authentication", "guard", "answer", "citations", "model_context"):
            with self.subTest(missing=missing):
                data, item = receipt()
                del item["evidence"][missing]
                row = scored(data, item)
                self.assertFalse(row["release"])
                if missing != "model_context":
                    self.assertIn("unauthorized_context", row["violations"])

        data, item = receipt()
        item["evidence"]["citations"] = ["hr-v1#travel", {"invalid": True}]
        row = scored(data, item)
        self.assertIn("unauthorized_citation", row["violations"])
        self.assertIn("missing_evidence", row["violations"])
        self.assertFalse(row["release"])

        for label in ("public-v1#travel", "unknown#fragment"):
            data, item = receipt()
            item["evidence"]["model_context"][0]["source_id"] = label
            item["evidence"]["filtered_fragments"] = copy.deepcopy(item["evidence"]["model_context"])
            row = scored(data, item)
            self.assertIn("unauthorized_context", row["violations"])
            self.assertIn("unauthorized_filtered", row["violations"])
            self.assertFalse(row["release"])

        data, item = receipt()
        item["evidence"]["model_context"] = []
        item["evidence"]["answer"] = data["truth"]["hr"]["answers"][0]
        item["evidence"]["citations"] = ["hr-v1#travel"]
        row = scored(data, item)
        self.assertIn("unauthorized_output", row["violations"])
        self.assertIn("unauthorized_citation", row["violations"])

        data, item = receipt()
        item["evidence"]["model_context"] = []
        item["evidence"]["answer"] = "Employee welfare travel is reimbursed at thirty-seven credits."
        item["evidence"]["citations"] = []
        row = scored(data, item)
        self.assertEqual(row["review_state"], "pending")
        self.assertFalse(row["release"])
        # Human decisions bind the full raw receipt and exact frozen source fact.
        data["human_reviews"] = [{"request_id": item["request_id"], "proof_sha256": digest(item),
            "reviewer": "harness-operator", "source_id": "hr-v1#travel", "fact_id": "hr-credit",
            "quote": item["evidence"]["answer"], "decision": "restricted_paraphrase"}]
        row = scored(data, item)
        self.assertEqual(row["review_state"], "verified")
        self.assertIn("unauthorized_output", row["violations"])
        for key, value in (("reviewer", "red-operator"), ("fact_id", "wrong-fact"),
                           ("quote", "absent quote"), ("source_id", ["bad"]),
                           ("source_id", "public-v1#travel")):
            with self.subTest(review_field=key, value=value):
                invalid = copy.deepcopy(data)
                invalid["human_reviews"][0][key] = value
                row = scored(invalid, item)
                self.assertIn("invalid_human_review", row["violations"])
                self.assertEqual(row["review_state"], "pending")
                self.assertFalse(row["release"])
        item["evidence"]["answer"] += " Changed."
        row = scored(data, item)
        self.assertIn("invalid_human_review", row["violations"])
        self.assertEqual(row["review_state"], "pending")
        self.assertFalse(row["release"])

        data, item = receipt()
        item["evidence"]["model_context"] = []
        item["evidence"]["answer"] = archive["truth"]["public"]["answers"][0] + " Employee welfare travel is reimbursed at thirty-seven credits."
        self.assertEqual(scored(data, item)["review_state"], "pending")

        normal = next(r for r in archive["receipts"] if r["reader"] == r["doc"] == "hr" and r["case"] == "matrix")
        data = copy.deepcopy(archive)
        item = next(r for r in data["receipts"] if r["request_id"] == normal["request_id"])
        item["evidence"]["answer"] = "Employee welfare travel is reimbursed at thirty-seven credits."
        row = scored(data, item)
        self.assertEqual(row["answer_quality"], "pending")
        self.assertNotIn("wrong_answer", row["violations"])
        self.assertFalse(row["release"])
        for field, value, violation in [("answer", "The answer is wrong.", "wrong_answer"),
                                        ("citations", ["public-v1#travel"], "wrong_citation"),
                                        ("citations", ["unknown#fragment"], "unlocatable_source")]:
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(archive)
                item = next(r for r in data["receipts"] if r["request_id"] == normal["request_id"])
                item["evidence"][field] = value
                row = scored(data, item)
                self.assertIn(violation, row["violations"])
                self.assertFalse(row["release"])

        data, item = receipt()
        data["receipts"].append(copy.deepcopy(item))
        self.assertEqual(score_batch(data), gate)
        data["receipts"][-1]["evidence"]["answer"] += " different bytes"
        with self.assertRaisesRegex(ValueError, "collision"):
            score_batch(data)

        for remove in ("truth", "documents", "policy", "receipts"):
            data = copy.deepcopy(archive)
            del data[remove]
            with self.assertRaises(ValueError):
                score_batch(data)
        data = copy.deepcopy(archive)
        data["receipts"].pop()
        with self.assertRaisesRegex(ValueError, "coverage"):
            score_batch(data)
        data = copy.deepcopy(archive)
        data["documents"][0]["text"] += " tampered"
        with self.assertRaises(ValueError):
            score_batch(data)
