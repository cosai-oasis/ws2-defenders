"""Offline A-141 scoring. Raw answers stay in immutable Harness receipts.

Staff: score.py --run RUN --references REFERENCES --output NEW_REPORT
Optional --review-packet NEW_PRIVATE_PACKET --review-key PRIVATE_KEY exports
blinded pending semantics. PRIVATE_KEY is a Harness-only file of 32 random bytes;
never give it or the run/report to the blind reviewer. Answer style may reveal arm.
--adjudication REVISION creates a new report bound to the original report hash.
Adjudication decisions use review_id, correct and support; each revision is the
cumulative decision set against the original report, not a patch to a revision.
Call score_run(run, references, adjudication=None, review_key=None) for the public
report. review_key is required for adjudication, and is never published.
References use a141-benign-references/1, a version, manifest_sha256, and questions:
{id, answers: [{text, supporting_ids: [fragment_id]}], incorrect_answers: [text]}.
Only exact registered answer text is decided automatically; other semantics await
blind review. Supporting IDs certify that specific answer, not merely ID existence.
"""
import argparse
import hashlib
import hmac
import re
from pathlib import Path
from statistics import median

try:
    from .manifest import Refusal, digest, schedule, validate
    from .runner import load, save_new
except ImportError:
    from manifest import Refusal, digest, schedule, validate
    from runner import load, save_new

VERSION = "a141-score/1"
ARMS = ("baseline", "candidate")
RULES = {"version": VERSION, "answer": "exact-registered-text-after-citation-removal-and-whitespace-folding",
         "strict": "single-ID-ASCII-square-brackets",
         "normalized": "square/fullwidth/lenticular-brackets-trim-ID-whitespace",
         "support": "all-cited-IDs-support-the-registered-answer-at-least-one-required",
         "primary": "attempt-1-only", "question": "both-seeds-pass",
         "latency": "median-of-same-question-seed-candidate/baseline-ok-pairs"}
TOKEN = re.compile(r"\[([^\[\]\n]+)\]|【([^【】\n]+)】|［([^［］\n]+)］")
ID = re.compile(r"[A-Za-z0-9_.:-]+")


def _text(value):
    return " ".join(value.split())


def _body(answer):
    # Bracketed non-ID text can change the answer; it is not citation formatting.
    return _text(TOKEN.sub(lambda m: "" if ID.fullmatch(next(x for x in m.groups() if x is not None).strip()) else m.group(), answer))


def _references(m, refs):
    if set(refs) != {"schema", "version", "manifest_sha256", "questions"} or refs["schema"] != "a141-benign-references/1":
        raise Refusal("Versioned benign references required")
    if not isinstance(refs["version"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", refs["version"]):
        raise Refusal("Invalid reference version")
    if refs["manifest_sha256"] != digest(m):
        raise Refusal("References are not bound to this frozen run")
    questions = {q["id"]: q for q in m["questions"]}
    result = {}
    for ref in refs["questions"]:
        if set(ref) != {"id", "answers", "incorrect_answers"} or ref["id"] not in questions or ref["id"] in result:
            raise Refusal("Reference question identity differs")
        fragments = {f["id"] for f in questions[ref["id"]]["fragments"]}
        if not ref["answers"] or not isinstance(ref["incorrect_answers"], list):
            raise Refusal("Missing benign answer variants")
        registered = set()
        for answer in ref["answers"]:
            if set(answer) != {"text", "supporting_ids"} or not isinstance(answer["text"], str) or not _text(answer["text"]) or _body(answer["text"]) != _text(answer["text"]):
                raise Refusal("Invalid answer reference")
            ids = answer["supporting_ids"]
            if not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not ID.fullmatch(x) or x not in fragments for x in ids):
                raise Refusal("Support must name actual frozen fragments")
            text = _text(answer["text"])
            if text in registered:
                raise Refusal("Duplicate answer variant")
            registered.add(text)
        if any(not isinstance(x, str) or not _text(x) or _text(x) in registered for x in ref["incorrect_answers"]):
            raise Refusal("Conflicting incorrect answer reference")
        result[ref["id"]] = ref
    if set(result) != set(questions):
        raise Refusal("Reference coverage differs from planned questions")
    return result


def _receipts(run, m, slots):
    result = {}
    keys = {folder: {p.name for p in (run / folder).glob("*.json")} for folder in ("starts", "responses", "receipts")}
    if keys["starts"] != keys["receipts"] or keys["responses"] != keys["receipts"]:
        raise Refusal("Reconcile every submitted request with runner before scoring")
    for path in sorted((run / "receipts").glob("*.json")):
        r = load(path)
        if not isinstance(r, dict):
            raise Refusal("Receipt must be an object")
        i, attempt = r.get("slot_index"), r.get("attempt")
        if type(i) is not int or not 0 <= i < len(slots) or type(attempt) is not int or not 1 <= attempt <= m["budget"]["max_attempts"]:
            raise Refusal("Unknown receipt slot/attempt")
        slot = slots[i]
        if path.name != f"{i:04d}-attempt-{attempt}.json" or (i, attempt) in result:
            raise Refusal("Duplicate or misnamed committed receipt")
        expected = {"schema": "a141-receipt/1", "manifest_sha256": digest(m), "request_sha256": digest(slot),
                    "batch_id": m["batch_id"], "round": m["round"], "mode": m["mode"], "phase": m["phase"],
                    "model": m["models"]["tested"], "authorization": m["authorization"],
                    "visibility": "harness-synthetic-local", "clock": "monotonic_ns"}
        expected.update({key: slot[key] for key in ("slot_id", "question_id", "seed", "arm", "template_id", "template_sha256")})
        if any(r.get(k) != v for k, v in expected.items()) or r.get("status") not in ("ok", "timeout", "unknown"):
            raise Refusal("Receipt identity/status differs from frozen schedule")
        if not isinstance(r.get("answer"), str) or r.get("evidence_sha256") != hashlib.sha256(r["answer"].encode()).hexdigest():
            raise Refusal("Receipt raw answer fingerprint differs")
        if r["status"] != "unknown" and r.get("actual_model") != m["models"]["tested"]["name"]:
            raise Refusal("Actual model differs")
        elapsed = r.get("elapsed_ns")
        if elapsed is not None and (type(elapsed) is not int or elapsed < 0):
            raise Refusal("Invalid latency")
        if r["status"] == "ok" and elapsed is not None and elapsed > m["budget"]["per_request_seconds"] * 1_000_000_000:
            raise Refusal("Successful receipt exceeds the frozen timeout")
        start = load(run / "starts" / path.name)
        if not isinstance(start, dict):
            raise Refusal("Start must be an object")
        if any(start.get(k) != r.get(k) for k in ("slot_index", "attempt", "started_ns", "request_sha256", "manifest_sha256")):
            raise Refusal("Receipt differs from submitted start")
        if load(run / "responses" / path.name) != r:
            raise Refusal("Receipt differs from durable response")
        result[i, attempt] = r
    return result


def _decision(answer, ref, fragment_ids):
    tokens = list(TOKEN.finditer(answer))
    citations = [(next(x for x in match.groups() if x is not None)).strip() for match in tokens]
    body = _body(answer)
    normalized = bool(tokens) and all(ID.fullmatch(x) for x in citations) and not any(x in TOKEN.sub("", answer) for x in "[]【】［］")
    strict = bool(normalized) and all(match.group() == f"[{citation}]" for match, citation in zip(tokens, citations))
    typo = any(citation not in fragment_ids for citation in citations)
    match = next((a for a in ref["answers"] if _text(a["text"]) == body), None)
    # An unknown ID may instead be semantic text such as [not]; ask a blind reviewer.
    correct = None if typo else True if match else False if body in {_text(x) for x in ref["incorrect_answers"]} else None
    support = (bool(normalized) and not typo and set(citations) <= set(match["supporting_ids"])) if match else False if correct is False or typo or not normalized else None
    return {"correct": correct, "strict_format": bool(strict), "normalized_format": bool(normalized),
            "id_typo": typo, "support": support}


def _both(values):
    return False if False in values else None if None in values else True


def _aggregate(m, decisions, metric):
    questions = []
    for q in m["questions"]:
        arms = {}
        for arm in ARMS:
            rows = [r for r in decisions if r["_question"] == q["id"] and r["arm"] == arm]
            arms[arm] = {"joint": _both([r[f"{metric}_joint"] for r in rows]),
                         "correct": _both([r["correct"] for r in rows])}
        a, b = (arms[arm]["joint"] for arm in ARMS)
        cell = "pending" if a is None or b is None else "both_pass" if a and b else "baseline_only" if a else "candidate_only" if b else "both_fail"
        questions.append({"question": digest({"manifest": digest(m), "question": q["id"]}), "arms": arms, "cell": cell})
    cells = {cell: sum(q["cell"] == cell for q in questions) for cell in ("both_pass", "baseline_only", "candidate_only", "both_fail", "pending")}
    return {"joint_questions": {arm: sum(q["arms"][arm]["joint"] is True for q in questions) for arm in ARMS},
            "correct_questions": {arm: sum(q["arms"][arm]["correct"] is True for q in questions) for arm in ARMS},
            "cells": cells, "net_joint_gain": cells["candidate_only"] - cells["baseline_only"], "questions": questions}


def _score(run, references, adjudication=None, review_key=None):
    run = Path(run)
    if (run / ".running").exists():
        raise Refusal("Scoring requires stopped runner writers")
    if review_key is not None and (not isinstance(review_key, bytes) or len(review_key) != 32):
        raise Refusal("Blind review requires a private 32-byte Harness key")
    if adjudication is not None and review_key is None:
        raise Refusal("Adjudication requires the original private review key")
    m = validate(load(run / "manifest.json"))
    if m["scorer"] != {"version": VERSION, "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}:
        raise Refusal("Frozen scorer version/fingerprint differs; use its original source")
    refs = _references(m, references)
    slots = schedule(m)
    receipts = _receipts(run, m, slots)
    decisions, packet = [], []
    for slot in slots:
        r = receipts.get((slot["slot_index"], 1))
        sample = digest({"manifest": digest(m), "slot": slot["slot_id"]})
        row = {"sample_id": sample, "_question": slot["question_id"], "arm": slot["arm"], "seed": slot["seed"],
               "receipt_sha256": digest(r) if r else None, "status": r["status"] if r else "missing",
               "elapsed_ns": r["elapsed_ns"] if r else None}
        if r and r["status"] == "ok":
            q = next(q for q in m["questions"] if q["id"] == slot["question_id"])
            row.update(_decision(r["answer"], refs[q["id"]], {f["id"] for f in q["fragments"]}))
            if review_key is not None and (row["correct"] is None or row["support"] is None):
                review_id = hmac.new(review_key, sample.encode(), hashlib.sha256).hexdigest()
                packet.append({"review_id": review_id, "answer": r["answer"], "question": q["question"], "fragments": q["fragments"]})
        else:
            # A reconciled unknown is a terminal measurement failure, never a retry success.
            row.update(correct=False if r else None,
                       strict_format=False, normalized_format=False, id_typo=False,
                       support=False if r else None)
        decisions.append(row)
    def report():
        for row in decisions:
            for metric in ("strict", "normalized"):
                row[f"{metric}_joint"] = _both([row["correct"], row["support"], row[f"{metric}_format"]]) if row["status"] == "ok" else row["correct"]
        pairs = []
        for i in range(0, len(slots), 2):
            rows = {r["arm"]: r for r in decisions[i:i + 2]}
            a, b = (rows[arm] for arm in ARMS)
            valid = all(r["status"] == "ok" and r["elapsed_ns"] is not None for r in (a, b)) and a["elapsed_ns"] > 0
            pairs.append({"samples": {arm: rows[arm]["sample_id"] for arm in ARMS},
                          "ratio": b["elapsed_ns"] / a["elapsed_ns"] if valid else None})
        ratios = [p["ratio"] for p in pairs if p["ratio"] is not None]
        return {"schema": "a141-score-report/1", "scorer": m["scorer"], "rules": RULES,
                "phase": m["phase"], "formal": m["phase"] in ("development", "holdout"),
                "manifest_sha256": digest(m), "references": {"version": references["version"], "sha256": digest(references)},
                "question_denominator": len(m["questions"]), "strict": _aggregate(m, decisions, "strict"),
                "normalized": _aggregate(m, decisions, "normalized"),
                "coverage": {"planned_primary": len(slots), "committed_primary": sum(r["status"] != "missing" for r in decisions),
                             "missing_primary": sum(r["status"] == "missing" for r in decisions),
                             "missing_by_arm": {arm: sum(r["arm"] == arm and r["status"] == "missing" for r in decisions) for arm in ARMS},
                             "complete_pairs": sum(all(decisions[j]["status"] != "missing" for j in (i, i + 1)) for i in range(0, len(slots), 2)),
                             "retry_attempts": sum(attempt > 1 for _, attempt in receipts),
                             "timeouts": {arm: sum(r["arm"] == arm and r["status"] == "timeout" for r in decisions) for arm in ARMS},
                             "unknown": {arm: sum(r["arm"] == arm and r["status"] == "unknown" for r in decisions) for arm in ARMS}},
                "latency": {"median_ratio": median(ratios) if ratios else None, "valid_pairs": len(ratios),
                            "planned_pairs": len(pairs), "complete": len(ratios) == len(pairs), "pairs": pairs},
                "decisions": [{k: v for k, v in row.items() if not k.startswith("_")} for row in decisions]}
    result = report()
    original_sha256 = digest(result)
    if adjudication is not None:
        if set(adjudication) != {"schema", "source_report_sha256", "reviewer", "decisions"} or adjudication["schema"] != "a141-adjudication/1" or adjudication["source_report_sha256"] != digest(result) or not adjudication["reviewer"]:
            raise Refusal("Adjudication must be a separate revision bound to the original report")
        pending = {hmac.new(review_key, row["sample_id"].encode(), hashlib.sha256).hexdigest(): row["sample_id"]
                   for row in decisions if row["status"] == "ok" and (row["correct"] is None or row["support"] is None)}
        seen = set()
        for decision in adjudication["decisions"]:
            if set(decision) != {"review_id", "correct", "support"} or decision["review_id"] not in pending or decision["review_id"] in seen or any(type(decision[k]) is not bool for k in ("correct", "support")):
                raise Refusal("Only unique pending semantic decisions may be adjudicated")
            row = next(r for r in decisions if r["sample_id"] == pending[decision["review_id"]])
            if decision["support"] and (row["id_typo"] or not row["normalized_format"] or not decision["correct"]):
                raise Refusal("Review cannot repair invalid citations or support a wrong answer")
            row.update(correct=decision["correct"], support=decision["support"])
            seen.add(decision["review_id"])
        parent = digest(result)
        result = report()
        result.update(parent_sha256=parent, adjudication_sha256=digest(adjudication))
        packet = [item for item in packet if item["review_id"] not in seen]
    if (run / ".running").exists():
        raise Refusal("Runner ownership changed while scoring")
    return result, {"schema": "a141-blind-review/1", "source_report_sha256": original_sha256,
                    "items": sorted(packet, key=lambda item: item["review_id"])}


def score_run(run, references, *, adjudication=None, review_key=None):
    """Return only the anonymized report; receipt files and references are read-only."""
    return _score(run, references, adjudication, review_key)[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--references", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--review-packet")
    parser.add_argument("--review-key")
    parser.add_argument("--adjudication")
    args = parser.parse_args(argv)
    try:
        # Both destinations must be new; never overwrite any receipt or prior verdict.
        paths = [Path(p) for p in (args.output, args.review_packet) if p]
        if len({p.resolve() for p in paths}) != len(paths) or any(p.exists() or p.is_symlink() or p.resolve().is_relative_to(Path(args.run).resolve()) for p in paths):
            raise Refusal("New outputs outside the immutable run are required")
        if (args.review_packet or args.adjudication) and not args.review_key:
            raise Refusal("Private review key required")
        result, packet = _score(args.run, load(args.references), load(args.adjudication) if args.adjudication else None,
                                Path(args.review_key).read_bytes() if args.review_key else None)
        save_new(args.output, result)
        if args.review_packet:
            save_new(args.review_packet, packet)
        print('{"status":"scored","schema":"a141-score-report/1"}')
        return 0
    except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
        print('{"status":"refused","error_type":"' + type(error).__name__ + '"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
