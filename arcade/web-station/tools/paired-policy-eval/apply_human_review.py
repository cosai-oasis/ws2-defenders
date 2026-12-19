#!/usr/bin/env python3
"""Apply one complete human batch to frozen local records, without inference."""
import argparse
import collections
import copy
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading

import rescore

require, digest = rescore.require, rescore.digest
ROOT = rescore.ROOT
OUTPUT_ROOT = ROOT / ".private-eval/human-review"
PIN_MANIFEST = "9901cd5075b2bd981ca347d2a554b6f042081d0e392db8f636871ee70e80f5d8"
RUBRIC = "arcade-human-adjudication/1"
SOURCE_KEYS = {"a105_summary", "private_blind_map", "a108_summary", "a108_slots",
               "a108_packet", "a108_report", "a108_protocol", "a108_input_manifest",
               "a105_historical_result", "a105_report"}
FIELDS = {"blind_id", "answer_verdict", "citation_verdict", "fragment_ids",
          "reason", "reviewer_alias", "reviewed_on"}
ANSWERS = {"correct", "partial", "incorrect", "unknown"}
CITATIONS = {"supports", "partially-supports", "missing", "unsupported", "id-issue", "uncertain"}
FILES = {"human-adjudicated-summary.json", "adjudication-receipt.json", "comparison-after-review.zh-TW.md"}


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def parse(data):
    return json.loads(data, object_pairs_hook=rescore.unique_object,
                      parse_constant=lambda _: require(False, "nonfinite JSON number"))


def unchanged(hashes):
    require(all(digest(Path(path).read_bytes()) == sha for path, sha in hashes.items()),
            "read-only source changed; no publication")


def read_sources(path):
    hashes = {}
    manifest = rescore.load(path, hashes, PIN_MANIFEST)
    require(manifest["schema"] == "arcade-human-review-source/1" and
            manifest["record_count"] == 108 and manifest["pending_count"] == 4 and
            set(manifest["sources"]) == SOURCE_KEYS, "source manifest schema/count")
    blobs = {}
    for key, entry in manifest["sources"].items():
        source = Path(entry["path"])
        require(not str(source).startswith(("\\\\", "//")), "network source refused")
        source = source.resolve(strict=True)
        require(not str(source).startswith(("\\\\", "//")) and source.is_file() and
                source.stat().st_size <= 4_000_000, "local source type/size")
        blobs[key] = source.read_bytes()
        require(digest(blobs[key]) == entry["sha256"], "pinned source digest mismatch: " + key)
        hashes[str(source)] = entry["sha256"]
    input_manifest, p, rows, cases, pending, checked = rescore.read_inputs(Path(manifest["sources"]["a108_input_manifest"]["path"]))
    hashes.update(checked)
    require(manifest["sources"]["private_blind_map"]["sha256"] == input_manifest["anchor_sha256"]["blind-map.json"],
            "private map differs from validated original anchor")
    records = [parse(line) for line in blobs["a108_slots"].splitlines() if line.strip()]
    global_ids = {f["id"] for s in p["sources"] for f in s["ordered_fragments"]}
    expected = [{"rubric_version": rescore.RUBRIC, "slot": row["slot"], "original": row,
                 **rescore.rescore(next(q for q in p["questions"] if q["id"] == row["question"]),
                                   row["final"], global_ids)} for row in rows]
    require(records == expected, "A-108 records do not match original evidence")
    old = parse(blobs["a108_summary"])
    require(old["models"] == rescore.aggregate(p, records) and old["pending_slots"] == pending and
            old["packet_cases"] == 4, "A-108 summary mismatch")
    require(blobs["a108_packet"] == rescore.packet(cases).encode("utf-8"), "blank packet membership/content mismatch")
    strict = rescore.baseline.summarize(p, rows)
    strict["excluded_warmups"] = 3
    require(parse(blobs["a105_summary"])["summary"] == strict, "A-105 summary mismatch")
    require({m: a["joint_pass"] for m, a in strict["models"].items()} == manifest["expected_strict_joint"], "strict baseline mismatch")
    require({m: a["normalized_joint_pass"] for m, a in old["models"].items()} == manifest["expected_normalized_joint"], "normalized baseline mismatch")
    slots = {entry["blind_id"]: entry["slot"] for entry in parse(blobs["private_blind_map"])}
    cases = [{**case, "slot": slots[case["blind_id"]]} for case in cases]
    unchanged(hashes)
    return p, records, cases, hashes, {key: entry["sha256"] for key, entry in manifest["sources"].items()}


def validate(payload, packet_sha, p, records, cases):
    require(type(payload) is dict and set(payload) == {"schema", "packet_sha256", "verdicts"}, "return root fields")
    require(payload["schema"] == "arcade-human-verdicts/1" and payload["packet_sha256"] == packet_sha, "return schema/blank packet hash mismatch")
    verdicts = payload["verdicts"]
    require(type(verdicts) is list and len(verdicts) == 4, "exactly four final verdicts required")
    by_id = {c["blind_id"]: c for c in cases}
    pending = [r for r in records if "pending-human" in r["normalized"].values()]
    require(len(cases) == len(by_id) == len(pending) == 4, "pending roster mismatch")
    # The pinned packet and mapping establish this join; no inferred answer matching.
    pending_by_slot = {r["slot"]: r for r in pending}
    require(all("slot" in c and c["slot"] in pending_by_slot for c in cases), "private case join missing")
    require(len({c["slot"] for c in cases}) == 4, "private case join not bijective")
    seen, accepted = set(), []
    for number, v in enumerate(verdicts, 1):
        prefix = "case " + str(number) + ": "
        require(type(v) is dict and set(v) == FIELDS, prefix + "unexpected/missing fields")
        require(all(type(v[k]) is str and v[k].strip() for k in FIELDS - {"fragment_ids"}), prefix + "nonblank text required")
        require(v["blind_id"] in by_id and v["blind_id"] not in seen, prefix + "unknown or repeated anonymous ID")
        seen.add(v["blind_id"])
        require(v["answer_verdict"] in ANSWERS and v["citation_verdict"] in CITATIONS, prefix + "invalid verdict enum")
        require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v["reviewed_on"]) is not None, prefix + "date must be YYYY-MM-DD")
        try:
            datetime.date.fromisoformat(v["reviewed_on"])
        except ValueError:
            raise ValueError(prefix + "invalid calendar date") from None
        case = by_id[v["blind_id"]]
        row = pending_by_slot[case["slot"]]
        q = next(q for q in p["questions"] if q["id"] == row["original"]["question"])
        require(case["final"] == row["original"]["final"] and case["question"] == q["question"],
                prefix + "joined question/answer mismatch")
        ids = v["fragment_ids"]
        require(type(ids) is list and all(type(x) is str and x in q["ordered_fragment_ids"] for x in ids) and
                len(ids) == len(set(ids)), prefix + "foreign, duplicate or malformed fragment ID")
        cite = v["citation_verdict"]
        require(cite not in {"supports", "partially-supports", "unsupported"} or bool(ids), prefix + "substantive finding needs supplied evidence")
        original = row["original"]["final"]["citations"]
        resolved = [c["resolved_id"] for c in row["citations"]]
        if cite in {"supports", "partially-supports"}:
            require(bool(original) and all(resolved) and bool(set(ids) & set(resolved)), prefix + "support needs relevant originally cited evidence and resolvable original IDs")
        if cite == "supports":
            require(v["answer_verdict"] != "incorrect" and set(resolved) <= set(ids), prefix + "contradictory support finding")
        require(cite != "missing" or not original, prefix + "original citations are present")
        require(cite != "id-issue" or any(c["resolved_id"] is None or c["format_issue"] for c in row["citations"]), prefix + "no original ID issue")
        accepted.append({"slot": row["slot"], "human": copy.deepcopy(v), "original_strict": row["strict"],
                         "original_normalized": row["normalized"],
                         "new": {"correctness": "human:" + v["answer_verdict"], "citation": "human:" + cite,
                                 "joint_pass": v["answer_verdict"] == "correct" and cite == "supports"}})
    require(seen == set(by_id), "missing anonymous case")
    return sorted(accepted, key=lambda x: x["human"]["blind_id"])


def build(p, records, accepted, packet_sha, batch_sha, source_digests, synthetic=False):
    assignments = {a["slot"]: a for a in accepted}
    views = {}
    for label, grade in (("a105_strict", "strict"), ("a108_normalized", "normalized"), ("human_adjudicated", "normalized")):
        rows = [{**r["original"], "grade": assignments[r["slot"]]["new"] if label == "human_adjudicated" and r["slot"] in assignments else r[grade]} for r in records]
        views[label] = rescore.baseline.summarize(p, rows)
        views[label]["excluded_warmups"] = 3
    for view in views.values():
        require(view["observed_measured"] == 108 and all(a["observed"] == 36 for a in view["models"].values()), "view denominator mismatch")
    normalized, human = views["a108_normalized"], views["human_adjudicated"]
    for name, arm in human["models"].items():
        for field in ("end_to_end", "server_total", "residence_split"):
            require(arm[field] == normalized["models"][name][field], "measurement changed")
    for a, b in zip(normalized["pairs"], human["pairs"]):
        require(all(a[k] == b[k] for k in ("A", "B", "planned", "B_minus_A", "residence_split")), "pair/latency changed")
    unresolved = collections.Counter(a["human"]["answer_verdict"] for a in accepted if a["human"]["answer_verdict"] in {"partial", "unknown"})
    unresolved.update(a["human"]["citation_verdict"] for a in accepted if a["human"]["citation_verdict"] in {"partially-supports", "uncertain"})
    return {"schema": "arcade-human-adjudicated-summary/1", "rubric_version": RUBRIC,
            "synthetic": synthetic, "source_manifest_sha256": None if synthetic else PIN_MANIFEST,
            "source_sha256": source_digests, "packet_sha256": packet_sha, "canonical_batch_sha256": batch_sha,
            "inference_replayed": False, "submitted": 4, "required": 4,
            "unresolved_human_outcomes": dict(unresolved), "views": views}


def report(summary):
    lines = ["# 人工裁決後三模型比較", "", "這份報告並列原始嚴格計分、格式正規化與四筆人工裁決後的完整 108 筆結果。人工裁決只覆蓋原待審四筆，時間沿用原量測。", "",
             "## 結果", "",
             "**合成演練，非正式人工結果。**" if summary["synthetic"] else "四筆最終裁決已整批驗證；本報告供操作員分享彙總。",
             "", "已提交 4/4；不確定與部分判定不計共同通過。未解決判定分類可重疊：" + json.dumps(summary["unresolved_human_outcomes"], ensure_ascii=False), ""]
    lines += ["human: 前綴代表人工裁決，其他標籤沿用原自動評分。human:unknown 表示評審無法判定，與模型原先的 unknown 棄答分開計數。", ""]
    for label, view in summary["views"].items():
        lines += ["## " + label, "", "| 模型 | 答案分布 | 引用分布 | 共同通過 | 端到端秒數 | 伺服器秒數 |", "|---|---|---|---:|---|---|"]
        for name, arm in view["models"].items():
            lines.append(f'| {name} | {json.dumps(arm["correctness"])} | {json.dumps(arm["citation"])} | {arm["joint_pass"]}/36 | {json.dumps(arm["end_to_end"])} | {json.dumps(arm["server_total"])} |')
        lines += ["", "| A → B（同題同種子） | 品質配對計數 | 延遲有效 n/36、中位數與 IQR 秒數 |", "|---|---|---|"]
        for pair in view["pairs"]:
            lines.append(f'| {pair["A"]} → {pair["B"]} | {json.dumps(pair["outcomes"])} | {json.dumps(pair["B_minus_A"])} |')
        lines.append("")
    lines += ["## 來源與限制", "", "Rubric：" + RUBRIC, "", "來源清單 SHA-256：" + (summary["source_manifest_sha256"] or "不適用（合成資料）"), "",
              "逐項來源 SHA-256：", "", rescore.literal(summary["source_sha256"]), "",
              "批次 SHA-256：" + summary["canonical_batch_sha256"], "",
              "原量測共 108 筆，每模型 36 筆，36 組同題同種子，排除 3 筆暖身。六題在三份文件各重複六次，只能作本機環境的描述性比較，沒有母體、顯著性或純生成速度主張。延遲包含原載入及生成，沿用原端到端、伺服器與配對有效分母，沒有重測、補零或推論。", "",
              "私人收據保留人工欄位與逐筆變更，只留本機；本彙總不含審查者、理由、匿名 ID 或槽位對照。原始引用未以審查者片段 ID 補填。"]
    return "\n".join(lines) + "\n"


def publish(root, packet_sha, batch_sha, contents, hashes):
    root.mkdir(parents=True, exist_ok=True)
    destination = root / packet_sha
    lock = root / ("." + packet_sha + ".publishing")
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError("publication busy; reconcile running importer before retry") from None
    stage = None
    try:
        if destination.exists():
            require(not destination.is_symlink() and destination.is_dir() and
                    {p.name for p in destination.iterdir()} == FILES and
                    all(p.is_file() and not p.is_symlink() for p in destination.iterdir()), "existing destination invalid; no overwrite")
            receipt = parse((destination / "adjudication-receipt.json").read_bytes())
            require(receipt["canonical_batch_sha256"] == batch_sha, "conflicting batch for packet; existing bundle unchanged")
            expected = parse(contents["adjudication-receipt.json"])
            require(set(receipt) == set(expected) and
                    all(receipt[k] == v for k, v in expected.items() if k != "returned_file_sha256") and
                    isinstance(receipt["returned_file_sha256"], str) and
                    re.fullmatch(r"[0-9a-f]{64}", receipt["returned_file_sha256"]) is not None and
                    all(digest((destination / name).read_bytes()) == sha for name, sha in expected["output_sha256"].items()), "existing bundle failed validation")
            unchanged(hashes)
            return destination
        stage = Path(tempfile.mkdtemp(prefix=".staging-", dir=root))
        for name, data in contents.items():
            with (stage / name).open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        unchanged(hashes)
        # Exclusive packet lock serializes cooperating importers on every platform.
        require(not destination.exists(), "destination appeared; no overwrite")
        os.rename(stage, destination)
        stage = None
        return destination
    finally:
        if stage is not None:
            shutil.rmtree(stage)
        lock.rmdir()


def apply(payload, raw, packet_sha, p, records, cases, hashes, source_digests, root, synthetic=False):
    accepted = validate(payload, packet_sha, p, records, cases)
    canonical = {**payload, "verdicts": sorted(payload["verdicts"], key=lambda v: v["blind_id"])}
    batch_sha = digest(encoded(canonical))
    summary = build(p, records, accepted, packet_sha, batch_sha, source_digests, synthetic)
    contents = {"human-adjudicated-summary.json": encoded(summary), "comparison-after-review.zh-TW.md": report(summary).encode("utf-8")}
    receipt = {"schema": RUBRIC, "synthetic": synthetic, "packet_sha256": packet_sha, "canonical_batch_sha256": batch_sha,
               "returned_file_sha256": digest(raw), "source_manifest_sha256": None if synthetic else PIN_MANIFEST,
               "source_sha256": source_digests, "accepted": accepted,
               "input_sha256_before": hashes, "input_sha256_after": hashes,
               "output_sha256": {name: digest(data) for name, data in contents.items()}}
    contents["adjudication-receipt.json"] = encoded(receipt)
    unchanged(hashes)
    return publish(root, packet_sha, batch_sha, contents, hashes)


def check_output(root, hashes):
    require(root == OUTPUT_ROOT.resolve(), "use the designated isolated .private-eval/human-review output root")
    require(all(not root.is_relative_to(Path(path).resolve().parent) and
                not Path(path).resolve().parent.is_relative_to(root) for path in hashes),
            "output overlaps an immutable source directory")


def run(manifest, verdict_path, root):
    root = root.resolve()
    check_output(root, {})
    git = ["git", "-c", "safe.directory=" + ROOT.as_posix()]
    require(subprocess.run(git + ["check-ignore", "-q", "--", root.relative_to(ROOT).as_posix()], cwd=ROOT).returncode == 0, "output must be Git-ignored")
    p, records, cases, hashes, source_digests = read_sources(manifest)
    check_output(root, hashes)
    return_hashes = {}
    payload = rescore.load(verdict_path, return_hashes)
    raw = verdict_path.read_bytes()
    require(digest(raw) == return_hashes[str(verdict_path.resolve())], "return changed while reading")
    result = apply(payload, raw, source_digests["a108_packet"], p, records, cases, hashes, source_digests, root)
    print(json.dumps({"state": "complete", "submitted": 4, "bundle": str(result)}))


def synthetic_fixture():
    """Artificial identifiers and judgments; no actual packet/map is accessed."""
    tags = ["llama3.2:3b", "bonsai-2:9b", "gpt-oss:20b"]
    p = {"models": [{"tag": x} for x in tags], "questions": [{"id": "SYN-Q" + str(i), "question": "Synthetic question " + str(i), "ordered_fragment_ids": ["SYN-REF"]} for i in range(6)]}
    records, cases = [], []
    for m, tag in enumerate(tags):
        for i in range(36):
            original = {"slot": f"SYN-{m}-{i}", "model": tag, "round": i // 6 + 1, "seed": i // 6 + 91,
                        "question": p["questions"][i % 6]["id"], "warmup": False, "status": "complete",
                        "request_without_model_sha256": str(i), "end_to_end_seconds": i + m / 10,
                        "total_duration": (i + 1) * 1000000000, "residence": "unknown",
                        "final": {"answer": "synthetic answer", "citations": ["SYN-REF"]}}
            strict_pass, normal_pass = i < [0, 21, 25][m], i < [1, 34, 25][m]
            def grade(passed):
                return {"correctness": "correct" if passed else "wrong", "citation": "valid-support" if passed else "unsupported-claim", "joint_pass": passed}
            strict, normalized = grade(strict_pass), grade(normal_pass)
            if m == 2 and i >= 32:
                strict = normalized = {"correctness": "pending-human", "citation": "pending-human", "joint_pass": False}
                cases.append({"blind_id": "B-" + format(i, "024x"), "slot": original["slot"],
                              "question": p["questions"][i % 6]["question"], "final": copy.deepcopy(original["final"])})
            original["grade"] = strict
            records.append({"slot": original["slot"], "original": original, "strict": strict, "normalized": normalized,
                            "citations": [{"resolved_id": "SYN-REF", "format_issue": False}]})
    payload = {"schema": "arcade-human-verdicts/1", "packet_sha256": "a" * 64,
               "verdicts": [{"blind_id": c["blind_id"], "answer_verdict": "correct", "citation_verdict": "supports",
                             "fragment_ids": ["SYN-REF"], "reason": "SYNTHETIC evidence", "reviewer_alias": "SYNTHETIC reviewer", "reviewed_on": "2026-12-04"} for c in cases]}
    return p, records, cases, payload


def self_check():
    p, records, cases, payload = synthetic_fixture()
    def rejected(operation):
        try:
            operation()
        except (ValueError, KeyError, TypeError, OSError):
            return
        raise AssertionError("invalid synthetic input accepted")
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        source = base / "synthetic-source.json"
        source.write_bytes(encoded(records))
        hashes = {str(source): digest(source.read_bytes())}
        def execute(value, label):
            return apply(value, encoded(value), payload["packet_sha256"], p, records, cases, hashes, {"synthetic": digest(source.read_bytes())}, base / label, True)
        original = copy.deepcopy(records)
        out = execute(payload, "pass")
        summary = parse((out / "human-adjudicated-summary.json").read_bytes())
        receipt = parse((out / "adjudication-receipt.json").read_bytes())
        assert summary["source_manifest_sha256"] is None and summary["synthetic"] is True
        assert receipt["source_manifest_sha256"] is None and receipt["synthetic"] is True
        for label, expected in (("a105_strict", [0, 21, 25]), ("a108_normalized", [1, 34, 25]), ("human_adjudicated", [1, 34, 29])):
            assert [summary["views"][label]["models"][m["tag"]]["joint_pass"] for m in p["models"]] == expected
        for label in summary["views"]:
            for pair in summary["views"][label]["pairs"]:
                assert pair["B_minus_A"]["n"] == 36 and sum(pair["outcomes"].values()) == 36
        before = {f.name: f.read_bytes() for f in out.iterdir()}
        reverse = copy.deepcopy(payload)
        reverse["verdicts"].reverse()
        assert execute(reverse, "pass") == out
        assert before == {f.name: f.read_bytes() for f in out.iterdir()}
        fail = copy.deepcopy(payload)
        for v in fail["verdicts"]:
            v.update(answer_verdict="incorrect", citation_verdict="unsupported")
        failed = execute(fail, "fail")
        assert parse((failed / "human-adjudicated-summary.json").read_bytes())["views"]["human_adjudicated"]["models"]["gpt-oss:20b"]["joint_pass"] == 25
        mixed = copy.deepcopy(payload)
        mixed["verdicts"][1].update(answer_verdict="partial", citation_verdict="partially-supports")
        mixed["verdicts"][2].update(answer_verdict="unknown", citation_verdict="uncertain", fragment_ids=[])
        mixed["verdicts"][3].update(answer_verdict="incorrect", citation_verdict="unsupported")
        mixed_out = execute(mixed, "mixed")
        ms = parse((mixed_out / "human-adjudicated-summary.json").read_bytes())
        assert ms["views"]["human_adjudicated"]["models"]["gpt-oss:20b"]["joint_pass"] == 26
        assert ms["unresolved_human_outcomes"] == {"partial": 1, "partially-supports": 1, "unknown": 1, "uncertain": 1}
        human_arm = ms["views"]["human_adjudicated"]["models"]["gpt-oss:20b"]
        assert human_arm["correctness"]["human:unknown"] == 1 and human_arm["citation"]["human:uncertain"] == 1
        check_output(OUTPUT_ROOT.resolve(), {})
        rejected(lambda: check_output(OUTPUT_ROOT.resolve().with_name("alternate"), {}))
        rejected(lambda: check_output(OUTPUT_ROOT.resolve(), {str(OUTPUT_ROOT / "source.json"): "0" * 64}))
        forged_cases = copy.deepcopy(cases)
        forged_cases[0]["slot"], forged_cases[1]["slot"] = forged_cases[1]["slot"], forged_cases[0]["slot"]
        rejected(lambda: validate(payload, payload["packet_sha256"], p, records, forged_cases))
        bads = []
        for field, value in (("blind_id", "unknown"), ("answer_verdict", "bad"), ("citation_verdict", "bad"), ("reviewed_on", "2026-02-30"), ("reason", " "), ("reviewer_alias", ""), ("fragment_ids", ["foreign"]), ("fragment_ids", ["SYN-REF", "SYN-REF"]), ("fragment_ids", []), ("citation_verdict", "missing"), ("citation_verdict", "id-issue"), ("answer_verdict", "incorrect")):
            bad = copy.deepcopy(payload)
            bad["verdicts"][3][field] = value
            bads.append(bad)
        bads += [{**payload, "verdicts": payload["verdicts"][:3]}, {**payload, "verdicts": [payload["verdicts"][0]] * 4}, {**payload, "packet_sha256": "b" * 64}, {**payload, "extra": True}]
        for i, bad in enumerate(bads):
            rejected(lambda: execute(bad, "invalid-" + str(i)))
            assert not (base / ("invalid-" + str(i))).exists()
        rejected(lambda: parse(b'{"schema":1,"schema":2}'))
        rejected(lambda: parse(b'\xff'))
        rejected(lambda: execute(mixed, "pass"))
        assert before == {f.name: f.read_bytes() for f in out.iterdir()}
        empty = base / "existing" / payload["packet_sha256"]
        empty.mkdir(parents=True)
        rejected(lambda: execute(payload, "existing"))
        assert not list(empty.iterdir())
        busy = base / "busy" / ("." + payload["packet_sha256"] + ".publishing")
        busy.mkdir(parents=True)
        rejected(lambda: execute(payload, "busy"))
        assert busy.is_dir() and not (busy.parent / payload["packet_sha256"]).exists()
        busy.rmdir()  # Synthetic stopped-importer recovery only; never clear a live lock.
        execute(payload, "busy")
        damaged = execute(payload, "damaged")
        receipt_path = damaged / "adjudication-receipt.json"
        receipt = parse(receipt_path.read_bytes())
        receipt["schema"] = "tampered"
        receipt_path.write_bytes(encoded(receipt))
        damaged_before = {f.name: f.read_bytes() for f in damaged.iterdir()}
        rejected(lambda: execute(payload, "damaged"))
        assert damaged_before == {f.name: f.read_bytes() for f in damaged.iterdir()}
        barrier, results = threading.Barrier(2), []
        def contender(value):
            barrier.wait()
            try:
                results.append(("accepted", execute(value, "race")))
            except ValueError:
                results.append(("refused", None))
        threads = [threading.Thread(target=contender, args=(value,)) for value in (payload, mixed)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()
        assert sorted(x[0] for x in results) == ["accepted", "refused"]
        assert len(list((base / "race").iterdir())) == 1
        for output in (out, failed, mixed_out):
            aggregate = (output / "human-adjudicated-summary.json").read_text() + (output / "comparison-after-review.zh-TW.md").read_text(encoding="utf-8")
            assert all(value not in aggregate for value in ("SYNTHETIC reviewer", "SYNTHETIC evidence", '"blind_id"', '"slot"', '"reviewer_alias"', '"reason"'))
        assert records == original
        unchanged(hashes)
        source.write_bytes(b"tampered")
        rejected(lambda: execute(payload, "tampered"))
        assert not (base / "tampered").exists()
    print("self-check: PASS (synthetic only; four-case atomic validation, three views, retry/conflict, concurrent publish, immutable latency; no inference)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-check", action="store_true")
    mode.add_argument("--run", type=Path, metavar="IGNORED_OUTPUT_ROOT")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--verdicts", type=Path)
    args = parser.parse_args()
    try:
        if args.self_check:
            self_check()
        else:
            if args.manifest is None or args.verdicts is None:
                parser.error("--run requires --manifest and --verdicts")
            run(args.manifest, args.verdicts, args.run)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        # Never print raw data, private paths or the blind-to-slot mapping.
        parser.exit(1, "human import refused: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__) + "\n")
