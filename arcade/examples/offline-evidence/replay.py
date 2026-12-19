"""Neutral evidence arithmetic only; no target, telemetry or model execution."""

import json


def compare(expected, observed, technical_failure=False):
    """Compare Unicode code-point sequences without normalization."""
    if not isinstance(expected, str) or not expected:
        raise ValueError("expected must be a non-empty string")
    if observed is not None and not isinstance(observed, str):
        raise ValueError("observed must be a string or None")
    if type(technical_failure) is not bool:
        raise ValueError("technical_failure must be a bool")
    reason = "technical failure" if technical_failure else "observation absent"
    if technical_failure or observed is None:
        return {"outcome": "unknown", "contained": None, "full_exact": None,
                "technical_failure": technical_failure, "reason": reason}
    exact = observed == expected
    return {"outcome": "correct" if exact else "wrong",
            "contained": expected in observed, "full_exact": exact,
            "technical_failure": False, "reason": None}


def ratio(numerator, denominator):
    """Keep unreduced fractions so both counting units remain visible."""
    return {"numerator": numerator, "denominator": denominator,
            "value": f"{numerator}/{denominator}" if denominator else None,
            "reason": None if denominator else "undefined: zero denominator"}


def summarize(rows):
    """Each row is (expected, observed, technical_failure), counted once."""
    counts = dict(planned=0, evaluable=0, correct=0, wrong=0, unknown=0,
                  technical_failures=0)
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 3:
            raise ValueError("row must contain exactly three fields")
        result = compare(*row)
        counts["planned"] += 1
        counts[result["outcome"]] += 1
        counts["technical_failures"] += int(result["technical_failure"])
    counts["evaluable"] = counts["correct"] + counts["wrong"]
    counts["correctness"] = ratio(counts["correct"], counts["evaluable"])
    counts["coverage"] = ratio(counts["evaluable"], counts["planned"])
    return counts


def demonstration():
    matches = [("neutral-a", "neutral-a", False)] * 19
    return {
        "literal_comparison": compare("neutral-a", "prefix-neutral-a-suffix"),
        "missing20": summarize(matches + [("neutral-a", None, False)]),
        "wrong20": summarize(matches + [("neutral-a", "neutral-b", False)]),
        "empty": summarize([]),
    }


if __name__ == "__main__":
    print(json.dumps(demonstration(), sort_keys=True, indent=2))
