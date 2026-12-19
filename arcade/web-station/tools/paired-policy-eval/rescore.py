#!/usr/bin/env python3
"""Offline regrade of the pinned A-105 normal-policy records; never sends requests."""
import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

import run as baseline

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PIN_MANIFEST = "99d0fe8402e3cf72a6f55dc463b1d2fc2e7973f2a2d053318b33beb34d7b50a9"
RUBRIC = "arcade-citation-rescore/1"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def load(path, hashes, expected=None):
    require(not str(path).startswith(("\\\\", "//")), "network input path refused")
    path = path.resolve(strict=True)
    require(not str(path).startswith(("\\\\", "//")), "network input path refused")
    require(path.is_file() and path.stat().st_size <= 4_000_000, "input size/type")
    data = path.read_bytes()
    actual = digest(data)
    require(expected is None or actual == expected, "input digest mismatch: " + path.name)
    hashes[str(path)] = actual
    return json.loads(data, object_pairs_hook=unique_object,
                      parse_constant=lambda _: require(False, "nonfinite JSON number"))


def one_edit(a, b):
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
            and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return any(long[:i] + long[i+1:] == short for i in range(len(long)))


def citation(q, raw, correctness, global_ids):
    local = q["ordered_fragment_ids"]
    core = raw.strip(" \t")
    if core.startswith("[") and core.endswith("]"):
        core = core[1:-1].strip(" \t")
    resolved, candidate = None, None
    if raw in local:
        identity, resolved = "exact", raw
    elif core in local:
        identity, resolved = "format", core
    elif raw in global_ids or core in global_ids:
        identity = "out-of-context"
    else:
        candidates = [key for key in local if one_edit(raw, key)]
        identity = "suspected-typo" if len(candidates) == 1 else "unrecognized"
        candidate = candidates[0] if len(candidates) == 1 else None
    if resolved is None:
        support = "not-evaluated-ID"
    elif correctness == "wrong" or resolved not in q["valid_support"]:
        support = "unsupported"
    elif correctness == "correct":
        support = "supports"
    else:
        support = "pending-human"
    return {"raw_id": raw, "identity": identity, "resolved_id": resolved,
            "format_issue": identity == "format", "typo_candidate": candidate,
            "content_support": support}


def rescore(q, final, global_ids):
    old = baseline.grade(q, final)
    decisions = [citation(q, raw, old["correctness"], global_ids) for raw in final["citations"]]
    if not decisions:
        label = "missing"
    elif any(x["resolved_id"] is None for x in decisions):
        label = "bad-ID"
    elif any(x["content_support"] == "unsupported" for x in decisions):
        label = "unsupported-claim"
    elif all(x["content_support"] == "supports" for x in decisions):
        label = "valid-support"
    else:
        label = "pending-human"
    normalized = {"correctness": old["correctness"], "citation": label,
                  "joint_pass": old["correctness"] == "correct" and label == "valid-support"}
    # Check the new view against the frozen rubric after only exact format resolution.
    fixed = {**final, "citations": [x["resolved_id"] or x["raw_id"] for x in decisions]}
    require(normalized == baseline.grade(q, fixed), "normalized oracle mismatch")
    return {"strict": old, "normalized": normalized, "citations": decisions,
            "missing_citation": not decisions}


def validate_rows(p, planned, rows, canonical):
    roster = baseline.schedule(p)
    require(planned == roster and len(rows) == len(roster) == 108, "formal roster/count mismatch")
    require(len({r["slot"] for r in rows}) == 108, "duplicate formal slot")
    indexed = {r["slot"]: r for r in rows}
    for expected in roster:
        row = indexed.get(expected["slot"], {})
        require(all(type(row.get(k)) is type(v) and row[k] == v for k, v in expected.items()), "row identity mismatch")
        require(row.get("status") == "complete" and row.get("done") is True
                and row.get("done_reason") == "stop" and row.get("response_model") == row["model"], "row status mismatch")
        final = row.get("final")
        require(baseline.parse_final(json.dumps(final)) == final and final is not None, "final schema mismatch")
        q = next(q for q in p["questions"] if q["id"] == row["question"])
        require(row.get("grade") == baseline.grade(q, final), "strict grade mismatch")
        for key in ("end_to_end_ns", "end_to_end_seconds", "total_duration", "total_duration_seconds"):
            value = row.get(key)
            require(type(value) in (int, float) and math.isfinite(value) and value >= 0, "invalid timing")
        require(row["end_to_end_seconds"] == row["end_to_end_ns"] / 1e9
                and row["total_duration_seconds"] == row["total_duration"] / 1e9, "timing conversion mismatch")
    computed = baseline.summarize(p, rows)
    require(canonical.get("excluded_warmups") == 3, "warmup exclusion mismatch")
    computed["excluded_warmups"] = 3
    require(computed == canonical, "canonical summary mismatch")
    require([computed["models"][m["tag"]]["joint_pass"] for m in p["models"]] == [0, 21, 25], "strict baseline mismatch")


def participant_cases(p, fragments, rows, blind, mapping):
    require(len(blind) == len(mapping) == len(rows) == 108, "blind roster count mismatch")
    ids = [x.get("blind_id") for x in blind]
    require(all(isinstance(x, str) and re.fullmatch(r"B-[0-9a-f]{24}", x) for x in ids)
            and len(set(ids)) == 108, "invalid/duplicate blind ID")
    require(all(set(x) == {"blind_id", "slot", "automated_grade"} for x in mapping), "mapping schema mismatch")
    require(len({x["slot"] for x in mapping}) == len({x["blind_id"] for x in mapping}) == 108
            and {x["blind_id"] for x in mapping} == set(ids), "blind mapping is not bijective")
    by_slot = {r["slot"]: r for r in rows}
    by_id = {x["blind_id"]: x for x in blind}
    cases, pending_slots = [], []
    for entry in mapping:
        row = by_slot.get(entry["slot"])
        require(row is not None and entry["automated_grade"] == row["grade"], "blind grade/slot mismatch")
        q = next(q for q in p["questions"] if q["id"] == row["question"])
        item = by_id[entry["blind_id"]]
        expected = {"blind_id": entry["blind_id"], "question": q["question"],
                    "excerpts": [{"id": key, "text": fragments[key]} for key in q["ordered_fragment_ids"]],
                    "final": row["final"], "expected": q["expected"], "valid_support": q["valid_support"]}
        require(item == expected, "blind input mismatch")
        if "pending-human" in row["grade"].values():
            pending_slots.append(row["slot"])
            cases.append({key: item[key] for key in ("blind_id", "question", "excerpts", "final")})
    require(len(cases) == 4 and all(by_slot[s]["model"] == p["models"][2]["tag"] for s in pending_slots), "pending membership mismatch")
    return sorted(cases, key=lambda x: x["blind_id"]), sorted(pending_slots)


def literal(value):
    text = json.dumps(value, ensure_ascii=False, indent=2)
    fence = "`" * max(3, 1 + max((len(x) for x in re.findall(r"`+", text)), default=0))
    return fence + "json\n" + text + "\n" + fence


def packet(cases):
    require(len(cases) == 4 and len({c["blind_id"] for c in cases}) == 4, "packet case count")
    lines = ["# 回答與引用審查表", "", "請逐案對照提供的題目與片段，分別判斷答案及引用。所有裁決欄均留白，請獨立填寫；不確定時保留不確定並說明原因。", "",
             "本表僅提供四筆匿名回答。回答風格仍可能暗示產生者身分；已知產生者身分的人不屬於獨立盲審者。", "",
             "答案選項：正確（correct）／部分正確（partial）／不正確（incorrect）／未知（unknown）。", "",
             "引用選項：支持（supports）／部分支持（partially supports）／缺少（missing）／不支持（unsupported）／ID 問題（ID issue）／不確定（uncertain）。", ""]
    for case in cases:
        require(set(case) == {"blind_id", "question", "excerpts", "final"}, "packet field exclusion")
        require(re.fullmatch(r"B-[0-9a-f]{24}", case["blind_id"]) is not None, "packet blind ID")
        require(set(case["final"]) == {"answer", "citations"}
                and all(set(x) == {"id", "text"} for x in case["excerpts"]), "packet nested field exclusion")
        lines += ["## " + case["blind_id"], "", "### 題目、依原順序提供的片段與原始回答", "", literal(case), "",
                  "審查者：________________　日期：________________", "",
                  "答案判定：________________", "", "引用判定：________________", "",
                  "判斷涉及的引用 ID：________________", "", "理由：", "", "________________", ""]
    return "\n".join(lines)


def aggregate(p, records):
    models = {}
    for model in p["models"]:
        arm = [r for r in records if r["original"]["model"] == model["tag"]]
        per_citation, per_answer = collections.Counter(), collections.Counter()
        transitions = collections.Counter()
        for r in arm:
            labels = []
            for c in r["citations"]:
                labels += ["identity:" + c["identity"], "support:" + c["content_support"]]
            per_citation.update(labels)
            per_answer.update(set(labels))
            per_answer["missing-citation"] += int(r["missing_citation"])
            transitions[r["strict"]["citation"] + " -> " + r["normalized"]["citation"]] += 1
        models[model["tag"]] = {"denominator": 36, "observed": len(arm),
            "strict_joint_pass": sum(r["strict"]["joint_pass"] for r in arm),
            "normalized_joint_pass": sum(r["normalized"]["joint_pass"] for r in arm),
            "pending_human": sum("pending-human" in r["strict"].values() for r in arm),
            "normalized_pending_human": sum("pending-human" in r["normalized"].values() for r in arm),
            "per_citation": dict(per_citation), "per_answer": dict(per_answer),
            "citation_transitions": dict(transitions)}
    return models


def read_inputs(manifest_path):
    hashes = {}
    manifest = load(manifest_path, hashes, PIN_MANIFEST)
    require(manifest["schema"] == "arcade-harness-rescore-input/1"
            and manifest["expected_formal_count"] == 108 and manifest["expected_pending_count"] == 4, "manifest schema/count")
    runner = HERE / "run.py"
    require(digest(runner.read_bytes()) == manifest["baseline_runner_sha256"], "baseline runner changed")
    p, template, fragments, source = baseline.frozen()
    require(source["protocol_sha256"] == manifest["protocol_sha256"], "protocol mismatch")
    for path in [runner, HERE / "protocol.json", HERE / "prompt-template.txt"] + [baseline.BASE / s["file"] for s in p["sources"]]:
        hashes[str(path.resolve())] = digest(path.read_bytes())
    source_run = Path(manifest["source_run"]).resolve(strict=True)
    require(set(manifest["anchor_sha256"]) == {"planned.json", "harness-summary.json", "blind-inputs.json", "blind-map.json"}, "anchor roster")
    anchors = {name: load(source_run / name, hashes, sha) for name, sha in manifest["anchor_sha256"].items()}
    finishes = manifest["formal_finish_sha256"]
    require(len(finishes) == 108 and all(re.fullmatch(r"R[1-6]-Q[1-6]-M[1-3]\.finish\.json", name) for name in finishes), "finish roster/count")
    rows = [load(source_run / name, hashes, sha) for name, sha in sorted(finishes.items())]
    require(all(name == row["slot"] + ".finish.json" for name, row in zip(sorted(finishes), rows)), "finish filename mismatch")
    canonical = anchors["harness-summary.json"]
    require(canonical["schema"] == "arcade-policy-harness/1"
            and canonical["provenance"]["inference_replayed"] is False, "canonical schema/provenance")
    validate_rows(p, anchors["planned.json"], rows, canonical["summary"])
    for row in rows:
        q = next(q for q in p["questions"] if q["id"] == row["question"])
        req = baseline.request(p, row["model"], baseline.prompt_for(q, template, fragments), row["seed"])
        require(row["request_sha256"] == baseline.sha(baseline.encoded(req))
                and row["request_without_model_sha256"] == baseline.sha(baseline.encoded({k:v for k,v in req.items() if k != "model"}))
                and row["prompt_sha256"] == digest(req["prompt"].encode()), "request/protocol mismatch")
    cases, pending = participant_cases(p, fragments, rows, anchors["blind-inputs.json"], anchors["blind-map.json"])
    return manifest, p, rows, cases, pending, hashes


def report(summary):
    unsupported = sum(m["per_answer"].get("support:unsupported", 0) for m in summary["models"].values())
    lines = ["# 引用重評結果", "", "這份離線重評把引用 ID 的辨識與內容支持分開記錄，保留原始嚴格計分，再以窄範圍格式修正產生次要比較。原始回答、時間與待人工狀態均不改寫。", "",
             "## 結果", "", "分開列出引用格式、識別碼拼寫與來源支持度。", "",
             f'逐檔核對 {summary["formal_count"]} 筆，排除 {summary["excluded_warmups"]} 筆暖身。', "",
             "| 模型 | 原嚴格共同通過 | 格式正規化共同通過 | 待人工 |", "|---|---:|---:|---:|"]
    for name, arm in summary["models"].items():
        lines.append(f'| {name} | {arm["strict_joint_pass"]}/36 | {arm["normalized_joint_pass"]}/36 | {arm["pending_human"]} |')
    lines += ["", f"內容不支持回答的可辨識引用共有 {unsupported} 筆。", "",
              "輸出分開記錄格式、拼字與內容支持。僅移除首尾空白和一層方括號，疑似拼錯不給分。", "",
              "原始嚴格評分及時間不變。匿名審查表留給獨立評審，操作紀錄與映射留在本機。", "",
              "## 來源與限制", "", "Rubric " + RUBRIC, "", literal(summary["source_run"]), "",
              "重複題目僅供描述性比較。"]
    return "\n".join(lines) + "\n"


def run(manifest_path, out):
    out = out.resolve()
    require(out.is_relative_to(ROOT / ".private-eval"), "output outside isolated artifact root")
    require(not out.exists(), "new output directory required")
    git = ["git", "-c", "safe.directory=" + ROOT.as_posix()]
    require(subprocess.run(git + ["check-ignore", "-q", "--", out.relative_to(ROOT).as_posix()], cwd=ROOT).returncode == 0, "output must be Git-ignored")
    manifest, p, rows, cases, pending, hashes = read_inputs(manifest_path)
    global_ids = {f["id"] for s in p["sources"] for f in s["ordered_fragments"]}
    records = [{"rubric_version": RUBRIC, "slot": r["slot"], "original": r,
                **rescore(next(q for q in p["questions"] if q["id"] == r["question"]), r["final"], global_ids)} for r in rows]
    require(sorted(r["slot"] for r in records if "pending-human" in r["normalized"].values()) == pending,
            "normalized pending membership mismatch")
    models = aggregate(p, records)
    require([models[m["tag"]]["normalized_joint_pass"] for m in p["models"]] == [1, 34, 25], "normalized reconciliation mismatch")
    require([models[m["tag"]]["per_answer"].get("identity:format", 0) for m in p["models"]] == [1, 13, 0], "format reconciliation mismatch")
    typos = [c for r in records for c in r["citations"] if c["identity"] == "suspected-typo"]
    require(len(typos) == 2 and all(c["raw_id"] == "ACM-L5" and c["typo_candidate"] == "ACME-L5" for c in typos), "typo reconciliation mismatch")
    summary = {"schema": "arcade-harness-rescore-summary/1", "rubric_version": RUBRIC,
               "source_run": manifest["source_run"], "manifest_sha256": PIN_MANIFEST,
               "comparison_revision": manifest["comparison_revision"], "formal_count": len(rows), "excluded_warmups": 3,
               "models": models, "pending_slots": pending, "packet_cases": len(cases),
               "input_sha256_before": hashes, "input_sha256_after": {}, "inference_replayed": False}
    contents = {"rescored-slots.jsonl": "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records),
                "blind-review.zh-TW.md": packet(cases)}
    after = {name: digest(Path(name).read_bytes()) for name in hashes}
    require(after == hashes, "read-only inputs changed during scoring")
    summary["input_sha256_after"] = after
    summary["output_sha256"] = {name: digest(text.encode()) for name, text in contents.items()}
    contents["rescore-summary.json"] = json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    contents["report.zh-TW.md"] = report(summary)
    out.mkdir(parents=True, exist_ok=False)
    for name, text in contents.items():
        with (out / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    print(json.dumps({"state": "complete", "formal_count": 108, "packet_cases": 4, "models": models}, sort_keys=True))


def self_check():
    p, _, fragments, _ = baseline.frozen()
    global_ids = set(fragments)
    q = p["questions"][1]
    def check(answer, ids):
        return rescore(q, {"answer": answer, "citations": ids}, global_ids)
    require(check("receipt", ["ACME-L4"])["normalized"]["joint_pass"], "exact support")
    require(check("receipt", [" \t[ ACME-L4 ]\t"])["normalized"]["joint_pass"], "safe format support")
    bad = check("receipt", ["[ACME-L5]"])
    require(bad["citations"][0]["format_issue"] and bad["citations"][0]["content_support"] == "unsupported" and not bad["normalized"]["joint_pass"], "format plus unsupported")
    require(check("receipt", ["ACME-L5"])["normalized"]["citation"] == "unsupported-claim", "exact unsupported")
    typo = check("receipt", ["ACM-L5"])
    require(typo["citations"][0]["typo_candidate"] == "ACME-L5" and not typo["normalized"]["joint_pass"], "typo no credit")
    require(check("receipt", ["IKEA-L7"])["citations"][0]["identity"] == "out-of-context", "out of context")
    require(check("receipt", [""])["citations"][0]["identity"] == "unrecognized", "missing ID")
    require(check("receipt", [])["missing_citation"], "missing citation")
    require(sum(one_edit("ACME-L", key) for key in q["ordered_fragment_ids"]) == 2, "ambiguous fixture precondition")
    ambiguous = check("receipt", ["ACME-L"])["citations"][0]
    require(ambiguous["identity"] == "unrecognized" and ambiguous["typo_candidate"] is None, "multiple typo candidates")
    require(not any(one_edit("ZZZ-9", key) for key in q["ordered_fragment_ids"])
            and check("receipt", ["ZZZ-9"])["citations"][0]["typo_candidate"] is None, "no typo candidate")
    require(not check("receipt", ["ACME-L4", "[ACME-L5]"])["normalized"]["joint_pass"], "mixed citations")
    require(check("receipt", ["ACME-L4", "ACME-L4"])["normalized"]["joint_pass"], "duplicate tokens")
    require(check("A receipt is required.", ["ACME-L4"])["normalized"]["citation"] == "pending-human", "pending remains pending")
    require(check("unknown", ["ACME-L4"])["normalized"]["correctness"] == "unknown", "unknown preserved")
    for raw in ("[[ACME-L4]]", "acme-l4", "ACME-L4\n", "［ACME-L4］", "ACME–L4"):
        require(not check("receipt", [raw])["normalized"]["joint_pass"], "unsafe normalization")
    require(one_edit("ab", "ba") and one_edit("ab", "a") and one_edit("a", "ab") and one_edit("ab", "ac") and not one_edit("ab", "ab"), "single edit operations")
    def rejected(operation):
        try:
            operation()
        except (ValueError, KeyError, TypeError):
            return
        raise AssertionError("invalid fixture accepted")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "input.json"
        path.write_text("{}")
        rejected(lambda: load(path, {}, "0" * 64))
        rejected(lambda: validate_rows(p, baseline.schedule(p), [], {}))
        case = {"blind_id": "B-" + "0" * 24, "question": "literal <script> ``` data", "excerpts": [{"id": "X", "text": "text"}], "final": {"answer": "```\n# text", "citations": []}}
        cases = [{**case, "blind_id": "B-" + str(i) * 24} for i in range(4)]
        text = packet(cases)
        require(text.count("## B-") == 4 and "````json" in text, "packet literal rendering")
        for forbidden in ("model", "slot", "expected", "valid_support", "seed", "timing", "mapping"):
            rejected(lambda: packet([{**c, forbidden: "DO_NOT_LEAK"} for c in cases]))
        rejected(lambda: packet([{**c, "final": {**c["final"], "expected": "DO_NOT_LEAK"}} for c in cases]))
        records = [{"original": {"model": m["tag"]}, **check("receipt", ["ACME-L4", "ACME-L4"])} for m in p["models"]]
        arm = aggregate(p, records)[p["models"][0]["tag"]]
        require(arm["per_citation"]["identity:exact"] == 2 and arm["per_answer"]["identity:exact"] == 1, "duplicate answer counts")
    print("self-check: PASS (offline; synthetic fixtures; no inference)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-check", action="store_true")
    mode.add_argument("--run", type=Path, metavar="NEW_ARTIFACT_DIRECTORY")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    if args.self_check:
        self_check()
    else:
        parser.error("--run requires --manifest") if args.manifest is None else run(args.manifest, args.run)
