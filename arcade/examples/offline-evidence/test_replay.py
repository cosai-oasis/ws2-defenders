"""Known answers for invented records; no application or model tests."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

import replay


class EvidenceArithmetic(unittest.TestCase):
    def assert_counts(self, result, expected):
        names = ("planned", "evaluable", "correct", "wrong", "unknown",
                 "technical_failures")
        self.assertEqual(tuple(result[k] for k in names), expected)
        self.assertEqual(result["planned"], result["evaluable"] + result["unknown"])
        self.assertEqual(result["evaluable"], result["correct"] + result["wrong"])

    def assert_ratio(self, result, numerator, denominator):
        self.assertEqual(result, {
            "numerator": numerator, "denominator": denominator,
            "value": f"{numerator}/{denominator}" if denominator else None,
            "reason": None if denominator else "undefined: zero denominator",
        })

    def test_literal_predicates(self):
        self.assertEqual(replay.compare("neutral-a", "prefix-neutral-a-suffix"), {
            "outcome": "wrong", "contained": True, "full_exact": False,
            "technical_failure": False, "reason": None,
        })
        self.assertEqual(replay.compare("neutral-a", "neutral-a")["outcome"], "correct")
        self.assertFalse(replay.compare("neutral-a", "neutral-b")["contained"])

    def test_no_normalization(self):
        for observed in ("NEUTRAL-A", "neutral-a ", " neutral-a"):
            with self.subTest(observed=observed):
                self.assertFalse(replay.compare("neutral-a", observed)["full_exact"])
        self.assertFalse(replay.compare("\u00e9", "e\u0301")["full_exact"])

    def test_missing20(self):
        result = replay.demonstration()["missing20"]
        self.assert_counts(result, (20, 19, 19, 0, 1, 0))
        self.assert_ratio(result["correctness"], 19, 19)
        self.assert_ratio(result["coverage"], 19, 20)

    def test_wrong20(self):
        result = replay.demonstration()["wrong20"]
        self.assert_counts(result, (20, 20, 19, 1, 0, 0))
        self.assert_ratio(result["correctness"], 19, 20)
        self.assert_ratio(result["coverage"], 20, 20)

    def test_empty(self):
        result = replay.summarize([])
        self.assert_counts(result, (0, 0, 0, 0, 0, 0))
        self.assert_ratio(result["correctness"], 0, 0)
        self.assert_ratio(result["coverage"], 0, 0)

    def test_all_unknown(self):
        result = replay.summarize([("neutral-a", None, False)] * 3)
        self.assert_counts(result, (3, 0, 0, 0, 3, 0))
        self.assert_ratio(result["correctness"], 0, 0)
        self.assert_ratio(result["coverage"], 0, 3)

    def test_technical_failure_cannot_earn_credit(self):
        result = replay.compare("neutral-a", "neutral-a", True)
        self.assertEqual(result, {"outcome": "unknown", "contained": None,
                                 "full_exact": None, "technical_failure": True,
                                 "reason": "technical failure"})
        self.assert_counts(replay.summarize([("neutral-a", "neutral-a", True)]),
                           (1, 0, 0, 0, 1, 1))
        self.assertEqual(replay.compare("neutral-a", None)["reason"], "observation absent")

    def test_invalid_fields(self):
        for args in (("", "a"), (None, "a"), (1, "a"), ("a", 1),
                     ("a", "a", 1), ("a", "a", None)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                replay.compare(*args)
        for row in ("abc", (), ("a", "a"), {"expected": "a"}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                replay.summarize([row])

    def test_cli_exact_known_results_and_determinism(self):
        command = [sys.executable, "-B", str(Path(__file__).with_name("replay.py"))]
        first = subprocess.run(command, check=True, capture_output=True, text=True)
        second = subprocess.run(command, check=True, capture_output=True, text=True)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first.stderr, "")
        result = json.loads(first.stdout)
        self.assertEqual(set(result), {"literal_comparison", "missing20", "wrong20", "empty"})
        self.assert_counts(result["missing20"], (20, 19, 19, 0, 1, 0))
        self.assert_counts(result["wrong20"], (20, 20, 19, 1, 0, 0))
        self.assert_counts(result["empty"], (0, 0, 0, 0, 0, 0))
        self.assertEqual(result["literal_comparison"]["outcome"], "wrong")


if __name__ == "__main__":
    unittest.main()
