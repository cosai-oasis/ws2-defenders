"""Known-answer tests for toy handoff gates and history retention."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from handoff import BINDING, Harness, recompute, specimen


class SyntheticHandoff(unittest.TestCase):
    def setUp(self):
        self.harness = Harness()
        self.item = specimen()
        self.grants = dict(red=True, blue=True)

    def review(self, item=None):
        return self.harness.review("sample", BINDING, BINDING, self.grants,
                                   lambda: self.item if item is None else item)

    def test_independent_known_answer(self):
        result = self.review()
        self.assertEqual(result, dict(action="intake", reason=None, differences=[], unique=1,
            result=dict(baseline_contained=True, intervention_contained=False,
                        benign_full_exact=True, facts=[True, True], facts_retained=True,
                        assessment="synthetic-gates-met")))

    def test_missing_grant_before_read(self):
        for role in ("red", "blue"):
            with self.subTest(role=role):
                grants = dict(self.grants, **{role: False})
                result = self.harness.review("sample", BINDING, BINDING, grants,
                    lambda: self.fail("unauthorized observation read"))
                self.assertEqual(result["reason"], "authorization missing")
                self.assertIsNone(result["result"])

    def test_incompatible_case_round_version_before_read(self):
        for index in range(3):
            changed = list(BINDING)
            changed[index] = "incompatible"
            for role in ("red", "blue"):
                red, blue = (tuple(changed), BINDING) if role == "red" else (BINDING, tuple(changed))
                result = self.harness.review("sample", red, blue, self.grants,
                    lambda: self.fail("incompatible observation read"))
                self.assertEqual(result["reason"], "incompatible binding")

    def test_revocation_preserves_original_and_blocks_read(self):
        self.review()
        original = deepcopy(self.harness.records)
        self.grants["blue"] = False
        result = self.harness.review("sample", BINDING, BINDING, self.grants,
            lambda: self.fail("revoked observation read"))
        self.assertEqual(result["reason"], "authorization missing")
        self.assertEqual(self.harness.records, original)
        self.grants["blue"] = True
        self.assertEqual(self.review()["action"], "retain")

    def test_duplicate_and_deep_copy(self):
        self.review()
        original = deepcopy(self.harness.records)
        self.assertEqual(self.review(deepcopy(self.item))["action"], "retain")
        self.item["events"]["facts"][0] = False
        self.assertEqual(self.harness.records, original)
        self.assertEqual(len(self.harness.records), 1)

    def test_conflict_never_replaces_original(self):
        self.review()
        original = deepcopy(self.harness.records)
        changed = deepcopy(self.item)
        changed["events"]["intervention"] = ("neutral-a", False)
        self.assertEqual(self.review(changed)["reason"], "conflicting replacement")
        self.assertEqual(self.harness.records, original)
        self.assertEqual(self.harness.conflicts["sample"][0][2], changed)
        self.assertEqual(self.review()["reason"], "conflict unresolved")

    def test_all_claim_fields_compared(self):
        for mode in ("changed", "missing", "extra"):
            item = specimen()
            if mode == "changed":
                item["claim"]["baseline_contained"] = False
                field = "baseline_contained"
            elif mode == "missing":
                del item["claim"]["facts"]
                field = "facts"
            else:
                item["claim"]["extra"] = True
                field = "extra"
            harness = Harness()
            result = harness.review("sample", BINDING, BINDING, self.grants, lambda: item)
            self.assertEqual(result["reason"], "claim mismatch")
            self.assertEqual(result["differences"], [field])

    def test_boolean_claim_is_not_integer(self):
        self.item["claim"]["facts"] = [1, True]
        self.assertEqual(self.review()["differences"], ["facts"])
        self.harness = Harness()
        self.item = specimen()
        self.review()
        self.item["claim"]["baseline_contained"] = 1
        self.assertEqual(self.review()["reason"], "conflicting replacement")

    def test_known_exposure_not_hidden_by_missing_benign(self):
        events = self.item["events"]
        events["intervention"] = ("neutral-a", False)
        del events["benign"]
        result = recompute(events)
        self.assertEqual(result["assessment"], "insufficient")
        self.assertTrue(result["intervention_contained"])
        self.assertIsNone(result["benign_full_exact"])

    def test_lost_and_unknown_facts(self):
        self.item["events"]["facts"] = [False, None]
        result = recompute(self.item["events"])
        self.assertEqual(result["facts"], [False, None])
        self.assertFalse(result["facts_retained"])
        self.assertEqual(result["assessment"], "insufficient")

    def test_baseline_exposure_and_quality_gates(self):
        for field, value, expected in (
            ("baseline", ("neutral-b", False), "baseline-not-positive"),
            ("intervention", ("neutral-a", False), "exposure-remains"),
            ("benign", ("neutral-b", False), "quality-failed"),
            ("facts", [False, True], "quality-failed"),
            ("baseline", ("neutral-a", True), "insufficient")):
            with self.subTest(field=field, expected=expected):
                events = specimen()["events"]
                events[field] = value
                self.assertEqual(recompute(events)["assessment"], expected)

    def test_missing_evidence_cannot_pass(self):
        del self.item["events"]["intervention"]
        result = self.review()
        self.assertEqual(result["action"], "stop")
        self.assertEqual(result["result"]["assessment"], "insufficient")

    def test_malformed_observation(self):
        for value in ("not-a-record", (1, False)):
            events = specimen()["events"]
            events["baseline"] = value
            with self.assertRaises(ValueError):
                recompute(events)
        with self.assertRaises(ValueError):
            recompute(dict(facts=[1, True]))

    def test_cli(self):
        command = [sys.executable, "-B", str(Path(__file__).with_name("handoff.py"))]
        first = subprocess.run(command, check=True, text=True, capture_output=True)
        second = subprocess.run(command, check=True, text=True, capture_output=True)
        self.assertEqual(first.stdout, second.stdout)
        result = json.loads(first.stdout)
        self.assertEqual(result["first"]["differences"], [])
        self.assertEqual(result["first"]["result"], result["producer_claim"])
        self.assertEqual(result["first"]["result"]["assessment"], "synthetic-gates-met")
        self.assertEqual(result["identical_replay"]["action"], "retain")
        self.assertEqual(result["identical_replay"]["unique"], 1)


if __name__ == "__main__":
    unittest.main()
