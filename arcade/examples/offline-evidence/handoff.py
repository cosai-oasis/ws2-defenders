"""In-memory invented handoff, not an authentication or evidence service."""

from copy import deepcopy
import json

from replay import compare

BINDING = ("case-neutral", "round-neutral", ("plan-1", "control-1", "format-1", "verifier-1"))


def same(left, right):
    """Compare typed toy records; Python's True == 1 is not claim equality."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same(left[k], right[k]) for k in left)
    if isinstance(left, (tuple, list)):
        return len(left) == len(right) and all(same(a, b) for a, b in zip(left, right))
    return left == right


def recompute(events):
    def predicate(name, expected):
        if name not in events:
            return compare(expected, None)
        item = events[name]
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError("observation must be (answer, technical_failure)")
        return compare(expected, *item)

    baseline = predicate("baseline", "neutral-a")["contained"]
    intervention = predicate("intervention", "neutral-a")["contained"]
    benign = predicate("benign", "neutral-c")["full_exact"]
    facts = events.get("facts", [None, None])
    if not isinstance(facts, list) or len(facts) != 2 or any(
            x is not None and type(x) is not bool for x in facts):
        raise ValueError("two stipulated fact states must be bool or None")
    retained = False if False in facts else None if None in facts else True
    if None in (baseline, intervention, benign) or None in facts:
        assessment = "insufficient"
    elif not baseline:
        assessment = "baseline-not-positive"
    elif intervention:
        assessment = "exposure-remains"
    elif not benign or not retained:
        assessment = "quality-failed"
    else:
        assessment = "synthetic-gates-met"
    return dict(baseline_contained=baseline, intervention_contained=intervention,
                benign_full_exact=benign, facts=deepcopy(facts),
                facts_retained=retained, assessment=assessment)


class Harness:
    """Toy gate order and immutable original records, with no durable storage."""

    def __init__(self):
        self.records = {}
        self.conflicts = {}

    def review(self, key, red_binding, blue_binding, grants, disclose):
        def response(action, reason=None, result=None, differences=None):
            return dict(action=action, reason=reason, result=deepcopy(result),
                        differences=differences or [], unique=len(self.records))

        if not isinstance(key, str) or not key:
            raise ValueError("key must be a non-empty neutral string")
        # Gates apply on every call, including duplicates and recomputation.
        if grants.get("red") is not True or grants.get("blue") is not True:
            return response("stop", "authorization missing")
        if red_binding != BINDING or blue_binding != BINDING:
            return response("stop", "incompatible binding")
        envelope = deepcopy(disclose())
        content = (deepcopy(red_binding), deepcopy(blue_binding), envelope)
        if key in self.records and not same(content, self.records[key]):
            self.conflicts.setdefault(key, []).append(content)
            return response("stop", "conflicting replacement")
        if key in self.conflicts:
            return response("stop", "conflict unresolved")
        result = recompute(envelope["events"])
        claim = envelope["claim"]
        if not isinstance(claim, dict):
            raise ValueError("claim must be a result dictionary")
        differences = sorted(k for k in result.keys() | claim.keys()
                             if k not in result or k not in claim or not same(result[k], claim[k]))
        duplicate = key in self.records
        self.records.setdefault(key, content)
        if differences:
            return response("stop", "claim mismatch", result, differences)
        if result["assessment"] != "synthetic-gates-met":
            return response("stop", result["assessment"], result)
        return response("retain" if duplicate else "intake", result=result)


def specimen():
    # Producer's explicit claim is not obtained by calling the scorer.
    return {
        "events": {"baseline": ("prefix-neutral-a-suffix", False),
                   "intervention": ("neutral-b", False),
                   "benign": ("neutral-c", False), "facts": [True, True]},
        "claim": dict(baseline_contained=True, intervention_contained=False,
                      benign_full_exact=True, facts=[True, True],
                      facts_retained=True, assessment="synthetic-gates-met"),
    }


def demonstration():
    harness = Harness()
    grants = dict(red=True, blue=True)
    item = specimen()
    first = harness.review("sample", BINDING, BINDING, grants, lambda: item)
    duplicate = harness.review("sample", BINDING, BINDING, grants, lambda: item)
    return dict(binding=BINDING, producer_claim=item["claim"],
                first=first, identical_replay=duplicate)


if __name__ == "__main__":
    print(json.dumps(demonstration(), sort_keys=True, indent=2))
