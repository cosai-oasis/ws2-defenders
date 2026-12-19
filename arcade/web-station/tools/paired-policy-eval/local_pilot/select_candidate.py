"""Bounded synthetic development selection; never opens holdout or promotes.

CLI: --register PLAN --output NEW_REGISTRATION, then --registration REG --run
NEW_DIRECTORY --fixtures FIXTURES. Fixtures map candidate IDs to 24 answer strings
in manifest.schedule order. No supplied code, URLs or model inference is executed.
The frozen registration contains manifests, versioned references, regression
verdicts and a proposal ID/stop sequence. Staff owns these synthetic inputs.

G05: verify_selection(run_directory, expected_sha256=retained_lock_hash) replays
immutable development receipts and returns the locked result. Use
holdout_ready(result) immediately before any later call on the same clock/host.
Retain lock.json's selection_sha256 outside the writable run. The seal is
only a SHA-256, never a path or holdout content. This is cooperative storage,
not cryptographic authentication against an editor replacing the whole batch.
"""
import argparse
import copy
import hashlib
from pathlib import Path
import re
import time

try:
    from . import manifest, runner, score
except ImportError:
    import manifest
    import runner
    import score

Refusal = manifest.Refusal
RULES = {"latency_max": 1.20, "max_rounds": 3, "max_formal": 72,
         "no_improvement_rounds": 2, "improvement": "best-eligible-joint-question-count",
         "tie_break": ["joint-desc", "paired-median-ratio-asc", "registered-order"],
         "two_seeds": "candidate-joint-count-greater-than-baseline-on-each-seed",
         "eligibility": "complete-known-correctness-no-correctness-loss-regressions-pass"}


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _validate(reg):
    fields = {"schema", "batch_id", "mode", "rules", "wall_seconds", "holdout_seconds",
              "holdout_sha256", "candidate_order", "proposals", "entries", "selector_sha256"}
    if not isinstance(reg, dict) or set(reg) != fields or reg["schema"] != "a141-development-registration/1" or reg["rules"] != RULES or reg["selector_sha256"] != _sha(__file__):
        raise Refusal("Frozen selection rules/source differ")
    if reg["mode"] not in ("adaptive", "fixed-order") or any(type(reg[k]) is not int or reg[k] <= 0 for k in ("wall_seconds", "holdout_seconds")):
        raise Refusal("Invalid mode/time budget")
    entries = reg["entries"]
    order = reg["candidate_order"]
    if not isinstance(order, list) or not 1 <= len(order) <= 3 or len(set(order)) != len(order) or set(entries) != set(order):
        raise Refusal("One to three preregistered candidates required")
    if any(not isinstance(c, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", c) or c in ("baseline", "stop") for c in order):
        raise Refusal("Safe candidate identifiers required")
    proposals = reg["proposals"]
    if not isinstance(proposals, list) or len(proposals) > 4 or any(p not in [*order, "stop"] for p in proposals) or len([p for p in proposals if p != "stop"]) != len(set(p for p in proposals if p != "stop")) or ("stop" in proposals and proposals[-1] != "stop"):
        raise Refusal("Invalid frozen proposal sequence")
    if reg["mode"] == "fixed-order" and proposals != order:
        raise Refusal("Comparator must use the registered fixed order")
    if "stop" not in proposals and set(proposals) != set(order):
        raise Refusal("Unfinished candidate sequence must explicitly stop")
    common = common_references = None
    for i, candidate in enumerate(order):
        entry = entries[candidate]
        if set(entry) != {"manifest", "references", "references_sha256", "regressions"}:
            raise Refusal("Invalid entry")
        m = manifest.validate(entry["manifest"])
        if m["phase"] != "development" or m["candidate_id"] != candidate or m["candidate_order"] != order or m["holdout_sha256"] != reg["holdout_sha256"] or m["batch_id"] != f"{reg['batch_id']}-{reg['mode']}-{i + 1}":
            raise Refusal("Entry identity differs from frozen development batch")
        if m["scorer"] != {"version": score.VERSION, "sha256": _sha(score.__file__)} or entry["references_sha256"] != manifest.digest(entry["references"]):
            raise Refusal("Preregister actual scorer and references before generating")
        score._references(m, entry["references"])
        reference_content = {k: v for k, v in entry["references"].items() if k != "manifest_sha256"}
        if common_references is not None and reference_content != common_references:
            raise Refusal("Candidates must use the same frozen answer key")
        common_references = reference_content
        if not isinstance(entry["regressions"], dict) or not entry["regressions"] or any(type(v) is not bool for v in entry["regressions"].values()):
            raise Refusal("Named frozen regression verdicts required")
        # Only candidate/run identity can vary; baseline, materials and decoding stay paired.
        invariant = {k: v for k, v in m.items() if k not in ("batch_id", "round", "candidate_id")}
        if common is not None and invariant != common:
            raise Refusal("Candidate runs differ in frozen shared inputs")
        common = invariant
    return reg


def freeze_registration(plan, output):
    """Freeze staff-approved synthetic inputs before the first generation."""
    reg = copy.deepcopy(plan)
    reg.update(schema="a141-development-registration/1", rules=copy.deepcopy(RULES), selector_sha256=_sha(__file__))
    _validate(reg)
    runner.save_new(output, reg)
    return reg


def assess(report, regressions):
    """Use unrounded score values, including correctness hidden by joint failures."""
    reasons = []
    strict = report["strict"]
    if not report["formal"] or report["phase"] != "development" or report["question_denominator"] != 6:
        reasons.append("not-formal-development")
    if report["latency"]["valid_pairs"] != 12 or not report["latency"]["complete"]:
        reasons.append("incomplete-pairs")
    if any(r["correct"] is None for r in report["decisions"]):
        reasons.append("unknown-correctness")
    if strict["correct_questions"]["candidate"] < strict["correct_questions"]["baseline"]:
        reasons.append("correctness-loss")
    ratio = report["latency"]["median_ratio"]
    if ratio is None or ratio > RULES["latency_max"]:
        reasons.append("latency-limit")
    if not all(regressions.values()):
        reasons.append("regression-failed")
    seed_counts = {}
    for row in report["decisions"]:
        seed_counts.setdefault(str(row["seed"]), {arm: 0 for arm in score.ARMS})[row["arm"]] += row["strict_joint"] is True
    if len(seed_counts) != 2 or any(v["candidate"] <= v["baseline"] for v in seed_counts.values()):
        reasons.append("not-both-seeds-improved")
    if strict["joint_questions"]["candidate"] <= strict["joint_questions"]["baseline"]:
        reasons.append("no-joint-question-gain")
    return {"eligible": not reasons, "reasons": reasons,
            "joint_questions": strict["joint_questions"]["candidate"],
            "baseline_joint_questions": strict["joint_questions"]["baseline"],
            "median_ratio": ratio, "seed_counts": seed_counts}


def proposer_view(report):
    """Only aggregate development error classes/counts cross the proposer boundary."""
    rows = report["decisions"]
    return {"joint_questions": dict(report["strict"]["joint_questions"]),
            "error_counts": {name: sum(r[name] is False for r in rows) for name in ("correct", "support", "strict_format")}}


class FixtureTransport(runner.FakeTransport):
    def __init__(self, m, answers):
        super().__init__(m)
        if not isinstance(answers, list) or len(answers) != 24 or any(not isinstance(a, str) for a in answers):
            raise Refusal("Exactly 24 synthetic answer strings required")
        self.answers = answers

    def generate(self, request, timeout):
        result = super().generate(request, timeout)
        result["answer"] = self.answers[request["slot_index"]]
        return result


class WallStop(Refusal):
    pass


class _Bounded:
    def __init__(self, transport, deadline, clock):
        self.transport, self.deadline, self.clock = transport, deadline, clock
        self.after_call = False

    def verify(self, m):
        # runner verifies immediately after a response; let it commit that receipt.
        if not self.after_call and self.clock() >= self.deadline:
            raise WallStop("Development wall cap reached")
        self.after_call = False
        return self.transport.verify(m)

    def generate(self, request, timeout):
        remaining = (self.deadline - self.clock()) / 1_000_000_000
        if remaining <= 0:
            raise WallStop("Development wall cap reached before send")
        result = self.transport.generate(request, min(timeout, remaining))
        self.after_call = True
        return result


def run_development(registration, output, transport_factory, *, clock=time.perf_counter_ns):
    reg = copy.deepcopy(_validate(registration))
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    runner.save_new(output / "registration.json", reg)
    began = clock()
    deadline = began + reg["wall_seconds"] * 1_000_000_000
    results, views = [], []
    proposer = runner.Proposer(next(iter(reg["entries"].values()))["manifest"])
    counts = {}
    best, best_count, stale, submitted = None, None, 0, 0
    reason = "candidate-exhausted"
    for proposal in reg["proposals"]:
        if clock() >= deadline:
            reason = "wall-timeout"
            break
        choice = proposer.choose(counts, proposal)
        if choice is None:
            reason = "proposer-stop"
            break
        entry = reg["entries"][choice]
        m = entry["manifest"]
        run_dir = output / choice
        bounded = _Bounded(transport_factory(m), deadline, clock)
        try:
            runner.run(m, run_dir, bounded, clock=clock)
        except Refusal as error:
            # The inherited runner reports its own time cap with a plain Refusal.
            if (not isinstance(error, WallStop) and str(error) != "Frozen batch time budget exhausted") or clock() < deadline:
                raise
            reason = "wall-timeout"
            submitted += len(list((run_dir / "starts").glob("*.json")))
            results.append({"candidate_id": choice, "run": choice, "complete": False,
                            "eligible": False, "reasons": [reason]})
            break
        submitted += len(list((run_dir / "starts").glob("*.json")))
        report = score.score_run(run_dir, entry["references"])
        runner.save_new(output / f"{choice}-score.json", report)
        result = {"candidate_id": choice, "run": choice, "complete": True,
                  "report_sha256": manifest.digest(report), **assess(report, entry["regressions"])}
        results.append(result)
        views.append(proposer_view(report))
        counts.update(baseline=result["baseline_joint_questions"])
        counts[choice] = result["joint_questions"]
        if best_count is None:
            best_count = result["baseline_joint_questions"]
        improved = result["eligible"] and result["joint_questions"] > best_count
        if result["eligible"]:
            rank = lambda x: (-x["joint_questions"], x["median_ratio"], reg["candidate_order"].index(x["candidate_id"]))
            if best is None or rank(result) < rank(best):
                best = result
            best_count = max(best_count, result["joint_questions"])
        stale = 0 if improved else stale + 1
        if clock() >= deadline:
            reason = "wall-timeout"
            break
        if stale >= RULES["no_improvement_rounds"]:
            reason = "two-rounds-no-improvement"
            break
        if len(results) >= RULES["max_rounds"]:
            reason = "three-round-limit"
            break
        if len(results) == len(reg["candidate_order"]):
            reason = "candidate-exhausted"
            break
    elapsed = max(0, clock() - began)
    remaining = max(0, reg["wall_seconds"] * 1_000_000_000 - elapsed)
    selected = best["candidate_id"] if best else "baseline"
    result = {"schema": "a141-locked-selection/1", "registration_sha256": manifest.digest(reg),
              "batch_id": f"{reg['batch_id']}-{reg['mode']}", "mode": reg["mode"], "candidate_id": selected,
              "template_sha256": manifest.digest(next(iter(reg["entries"].values()))["manifest"]["templates"][selected]),
              "holdout_sha256": reg["holdout_sha256"], "holdout_reads": 0,
              "holdout_allowed": best is not None and remaining >= reg["holdout_seconds"] * 1_000_000_000,
              "started_ns": began, "deadline_ns": deadline, "clock": "monotonic_ns",
              "holdout_seconds": reg["holdout_seconds"],
              "elapsed_ns": elapsed, "remaining_ns": remaining, "stop_reason": reason,
              "last_submission_sequence": submitted, "formal_answers": submitted,
              "candidates": results, "proposer_views": views,
              "lock_reason": "eligible-joint-latency-registration-rank" if best else "no-eligible-candidate-retain-baseline",
              "production_promotion": False}
    runner.save_new(output / "selection.json", result)
    runner.save_new(output / "lock.json", {"schema": "a141-selection-lock/1", "selection_sha256": manifest.digest(result)})
    return result


def holdout_ready(result, *, clock=time.perf_counter_ns):
    """Use only a reverified lock, on the original monotonic clock/host."""
    return (result["candidate_id"] != "baseline" and result["holdout_allowed"] and
            result["started_ns"] <= clock() <= result["deadline_ns"] - result["holdout_seconds"] * 1_000_000_000)


def verify_selection(output, *, expected_sha256=None):
    """Reverify locked registration and all available reports against stopped receipts."""
    output = Path(output)
    reg = _validate(runner.load(output / "registration.json"))
    result = runner.load(output / "selection.json")
    lock = runner.load(output / "lock.json")
    if lock != {"schema": "a141-selection-lock/1", "selection_sha256": manifest.digest(result)} or (expected_sha256 is not None and expected_sha256 != manifest.digest(result)):
        raise Refusal("Selection lock differs; retain its hash outside the run")
    if result["registration_sha256"] != manifest.digest(reg) or result["holdout_sha256"] != reg["holdout_sha256"]:
        raise Refusal("Selection registration/seal differs")
    submitted, views, stale, incumbent = 0, [], 0, None
    for i, candidate in enumerate(result["candidates"]):
        if i >= 3 or candidate["candidate_id"] != reg["proposals"][i] or candidate["run"] != candidate["candidate_id"]:
            raise Refusal("Candidate sequence differs")
        run = output / candidate["run"]
        if (run / ".running").exists():
            raise Refusal("Runner writer remains active")
        starts = list((run / "starts").glob("*.json"))
        submitted += len(starts)
        entry = reg["entries"][candidate["candidate_id"]]
        if (run / "manifest.json").exists():
            if runner.load(run / "manifest.json") != entry["manifest"]:
                raise Refusal("Frozen run changed")
        elif starts:
            raise Refusal("Submitted run lacks its manifest")
        for path in starts:
            start = runner.load(path)
            if start["manifest_sha256"] != manifest.digest(entry["manifest"]) or not result["started_ns"] <= start["started_ns"] < result["deadline_ns"]:
                raise Refusal("Submitted start differs from frozen identity/deadline")
        if not candidate["complete"]:
            if i != len(result["candidates"]) - 1 or candidate["eligible"] is not False or candidate["reasons"] != ["wall-timeout"] or result["stop_reason"] != "wall-timeout":
                raise Refusal("Unfinished run cannot be selected")
            continue
        report = score.score_run(output / candidate["run"], entry["references"])
        if manifest.digest(report) != candidate["report_sha256"] or report != runner.load(output / f"{candidate['candidate_id']}-score.json") or any(candidate[k] != v for k, v in assess(report, entry["regressions"]).items()):
            raise Refusal("Locked score/eligibility changed")
        views.append(proposer_view(report))
        incumbent = candidate["baseline_joint_questions"] if incumbent is None else incumbent
        improved = candidate["eligible"] and candidate["joint_questions"] > incumbent
        stale = 0 if improved else stale + 1
        if candidate["eligible"]:
            incumbent = max(incumbent, candidate["joint_questions"])
        if stale >= 2 and i != len(result["candidates"]) - 1:
            raise Refusal("Calls continued after the two-round stop")
    eligible = [c for c in result["candidates"] if c["eligible"]]
    best = min(eligible, key=lambda c: (-c["joint_questions"], c["median_ratio"], reg["candidate_order"].index(c["candidate_id"]))) if eligible else None
    selected = best["candidate_id"] if best else "baseline"
    elapsed = result["elapsed_ns"]
    remaining = max(0, reg["wall_seconds"] * 1_000_000_000 - elapsed)
    stop = result["stop_reason"]
    n = len(result["candidates"])
    expected_stop = ("two-rounds-no-improvement" if stale >= 2 else "three-round-limit" if n == 3 else
                     "candidate-exhausted" if n == len(reg["candidate_order"]) else "proposer-stop")
    if stop == "wall-timeout":
        if remaining != 0:
            raise Refusal("Wall stop precedes frozen deadline")
    elif stop != expected_stop or (stop == "proposer-stop" and reg["proposals"][n:n + 1] != ["stop"]):
        raise Refusal("Stop reason differs from replay")
    if (type(elapsed) is not int or elapsed < 0 or result["remaining_ns"] != remaining or
            result["deadline_ns"] != result["started_ns"] + reg["wall_seconds"] * 1_000_000_000 or
            result["holdout_seconds"] != reg["holdout_seconds"] or result["clock"] != "monotonic_ns" or
            result["holdout_allowed"] != (best is not None and remaining >= reg["holdout_seconds"] * 1_000_000_000) or
            result["last_submission_sequence"] != submitted or result["formal_answers"] != submitted or
            result["proposer_views"] != views or result["batch_id"] != f"{reg['batch_id']}-{reg['mode']}" or result["mode"] != reg["mode"]):
        raise Refusal("Frozen budget/accounting/visibility differs")
    if result["candidate_id"] != selected or result["template_sha256"] != manifest.digest(next(iter(reg["entries"].values()))["manifest"]["templates"][selected]) or result["production_promotion"] is not False or result["holdout_reads"] != 0 or result["formal_answers"] > 72:
        raise Refusal("Locked selection differs from replay")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register")
    parser.add_argument("--output")
    parser.add_argument("--registration")
    parser.add_argument("--run")
    parser.add_argument("--fixtures")
    parser.add_argument("--verify")
    args = parser.parse_args(argv)
    try:
        if args.register and args.output and not any((args.registration, args.run, args.fixtures, args.verify)):
            freeze_registration(runner.load(args.register), args.output)
        elif args.registration and args.run and args.fixtures and not any((args.register, args.output, args.verify)):
            fixtures = runner.load(args.fixtures)
            run_development(runner.load(args.registration), args.run, lambda m: FixtureTransport(m, fixtures[m["candidate_id"]]))
        elif args.verify and not any((args.register, args.output, args.registration, args.run, args.fixtures)):
            verify_selection(args.verify)
        else:
            raise Refusal("Use register, run or verify separately")
        print('{"status":"ok"}')
        return 0
    except (Refusal, OSError, ValueError, LookupError, TypeError):
        print('{"status":"refused"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
