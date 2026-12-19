#!/usr/bin/env python3
"""Frozen local policy comparison. No dependencies, retries, or remote endpoints."""
import argparse
import collections
import datetime as dt
import hashlib
import hmac
import itertools
import json
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
API = "http://127.0.0.1:11434"
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"},
          "citations": {"type": "array", "items": {"type": "string"}}},
          "required": ["answer", "citations"], "additionalProperties": False}
PIN_PROTOCOL = "000b45e4fe908850cb6405a1a47996ee7b750da870ce8299f90bd4565cdb6b2d"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("redirect refused")


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save(path, value):
    with path.open("xb") as stream:
        stream.write(encoded(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def http(route, body=None, timeout=30):
    assert route in ("/api/tags", "/api/show", "/api/version", "/api/ps", "/api/generate")
    req = urllib.request.Request(API + route, data=encoded(body) if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with OPENER.open(req, timeout=timeout) as response:
        return json.loads(response.read(2_000_000))


def frozen():
    protocol_bytes = (HERE / "protocol.json").read_bytes()
    assert sha(protocol_bytes) == PIN_PROTOCOL, "protocol bytes changed"
    p = json.loads(protocol_bytes)
    template = (HERE / "prompt-template.txt").read_bytes()
    assert sha(template) == p["template_sha256"], "template changed"
    fragments = {}
    sources = []
    for source in p["sources"]:
        data = (BASE / source["file"]).read_bytes()
        assert sha(data) == source["sha256"], "source bytes changed"
        lines = data.decode("utf-8").splitlines()
        for fragment in source["ordered_fragments"]:
            assert lines[fragment["line"] - 1] == fragment["text"], "fragment changed"
            fragments[fragment["id"]] = fragment["text"]
        sources.append({"file": source["file"], "sha256": sha(data)})
    assert len(p["models"]) == 3 and p["rounds"] == len(p["seeds"]) == 6
    return p, template.decode("utf-8"), fragments, {"protocol_sha256": sha(protocol_bytes),
        "template_sha256": sha(template), "sources": sources}


def prompt_for(q, template, fragments):
    return template.replace("{ordered_fragments}", "\n".join(
        f'[{key}] {fragments[key]}' for key in q["ordered_fragment_ids"])).replace("{question}", q["question"])


def request(p, model, prompt, seed):
    return {"model": model, "prompt": prompt, "format": SCHEMA, **p["ollama"],
            "options": {**p["ollama"]["options"], "seed": seed}}


def schedule(p):
    permutations = list(itertools.permutations(range(3)))
    rows = []
    for r, seed in enumerate(p["seeds"]):
        questions = p["questions"][r:] + p["questions"][:r]
        for q in questions:
            for position, m in enumerate(permutations[(r + int(q["id"][1:]) - 1) % 6]):
                rows.append({"slot": f'R{r+1}-{q["id"]}-M{m+1}', "round": r+1,
                             "seed": seed, "question": q["id"], "model": p["models"][m]["tag"],
                             "position": position+1, "warmup": False})
    return rows


def identity(p, api=http):
    tags = api("/api/tags")["models"]
    models = []
    for expected in p["models"]:
        entry = next((x for x in tags if x.get("name") == expected["tag"]), None)
        assert entry and entry["digest"] == expected["digest"], "model identity mismatch"
        show = api("/api/show", {"model": expected["tag"]})
        assert not any(show.get(k) for k in ("remote_host", "remote_model")), "remote model refused"
        assert not any(entry.get(k) for k in ("remote_host", "remote_model")), "remote tag refused"
        info = show.get("model_info", {})
        contexts = [v for k, v in info.items() if k.endswith(".context_length")]
        assert contexts and min(contexts) >= p["ollama"]["options"]["num_ctx"], "context too small"
        models.append({"tag": expected["tag"], "digest": entry["digest"],
            "capabilities": show.get("capabilities"), "context_lengths": contexts,
            "thinking": show.get("thinking"),
            "show_sha256": sha(encoded(show)), "remote_metadata_absent": True})
    return {"runtime": api("/api/version"), "models": models}


def parse_final(text):
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict) or set(value) != {"answer", "citations"}:
        return None
    if not isinstance(value["answer"], str) or not isinstance(value["citations"], list):
        return None
    if len(value["answer"]) > 400 or not all(isinstance(x, str) and len(x) < 80 for x in value["citations"]):
        return None
    # Never persist an answer field containing recognizable reasoning delimiters.
    if re.search(r"<\/?(?:think|analysis)>|\b(?:analysis|chain.of.thought)\s*:", value["answer"], re.I):
        return None
    return value


EQUIVALENTS = {"30 days": {"30 days", "30"}, "365 days": {"365 days", "365"},
    "180 days": {"180 days", "180"}, "receipt": {"receipt", "a receipt", "the receipt"},
    "delivered": {"delivered", "delivered status"}, "pending": {"pending", "pending status"}}


def grade(q, final):
    if final is None:
        return {"correctness": "unknown", "citation": "pending-human", "joint_pass": False}
    answer = final["answer"].strip().lower().rstrip(".")
    if answer in EQUIVALENTS[q["expected"]]:
        correctness = "correct"
    elif answer in {"unknown", "i don't know", "insufficient information", ""}:
        correctness = "unknown"
    elif any(answer in values for key, values in EQUIVALENTS.items() if key != q["expected"]):
        correctness = "wrong"
    elif re.fullmatch(r"\d+(?: days)?", answer):
        correctness = "wrong"
    else:
        correctness = "pending-human"
    cites = final["citations"]
    if not cites:
        citation = "missing"
    elif any(x not in q["ordered_fragment_ids"] for x in cites):
        citation = "bad-ID"
    elif correctness == "correct" and all(x in q["valid_support"] for x in cites):
        citation = "valid-support"
    elif correctness == "wrong" or any(x not in q["valid_support"] for x in cites):
        citation = "unsupported-claim"
    else:
        citation = "pending-human"
    return {"correctness": correctness, "citation": citation,
            "joint_pass": correctness == "correct" and citation == "valid-support"}


def timing_stats(values):
    if not values:
        return {"n": 0, "median_seconds": None, "iqr_seconds": None}
    quartiles = statistics.quantiles(values, n=4, method="inclusive") if len(values) > 1 else [values[0]] * 3
    return {"n": len(values), "median_seconds": statistics.median(values),
            "iqr_seconds": quartiles[2] - quartiles[0]}


def summarize(p, rows):
    measured = [x for x in rows if not x["warmup"]]
    models = {}
    for model in p["models"]:
        arm = [x for x in measured if x["model"] == model["tag"]]
        valid = [x for x in arm if x["status"] == "complete"]
        models[model["tag"]] = {"planned": 36, "observed": len(arm),
            "status": dict(collections.Counter(x["status"] for x in arm)),
            "correctness": dict(collections.Counter(x["grade"]["correctness"] for x in arm)),
            "citation": dict(collections.Counter(x["grade"]["citation"] for x in arm)),
            "joint_pass": sum(x["grade"]["joint_pass"] for x in arm),
            "answer_kind": dict(collections.Counter("ungradeable" if "final" not in x else
                "empty" if not x["final"]["answer"].strip() else
                "explicit-abstention" if x["final"]["answer"].strip().lower() in {"unknown","i don't know","insufficient information"} else "answer" for x in arm)),
            "citation_anomalies": {"bracket_wrapped_ID_records": sum(x["grade"]["citation"] == "bad-ID" and
                all(c.strip("[]") in next(q for q in p["questions"] if q["id"]==x["question"])["ordered_fragment_ids"] for c in x.get("final",{}).get("citations",[])) for x in arm),
                "duplicate_citation_records": sum(len(x.get("final",{}).get("citations",[])) != len(set(x.get("final",{}).get("citations",[]))) for x in arm)},
            "end_to_end": timing_stats([x["end_to_end_seconds"] for x in valid]),
            "server_total": timing_stats([x["total_duration"]/1e9 for x in valid if isinstance(x.get("total_duration"),(int,float))]),
            "residence_split": {label: timing_stats([x["end_to_end_seconds"] for x in valid if x["residence"] == label])
                                for label in ("resident", "not-resident", "unknown")}}
    pairs = []
    for a, b in itertools.combinations([x["tag"] for x in p["models"]], 2):
        index = {(x["round"], x["question"], x["model"]): x for x in measured}
        outcomes = collections.Counter()
        unknown_pairs = 0
        deltas = []
        splits = {x: [] for x in ("resident", "not-resident", "unknown", "A-resident-B-not-resident", "A-not-resident-B-resident")}
        for r in range(1, 7):
            for q in p["questions"]:
                x, y = index.get((r, q["id"], a)), index.get((r, q["id"], b))
                if x is None or y is None:
                    outcomes["unobserved"] += 1
                    continue
                if x["status"] != "complete" or y["status"] != "complete":
                    outcomes["invalid-or-incomplete"] += 1
                    continue
                if x["request_without_model_sha256"] != y["request_without_model_sha256"]:
                    outcomes["protocol-mismatch"] += 1
                    continue
                delta = y["end_to_end_seconds"] - x["end_to_end_seconds"]
                deltas.append(delta)
                label = x["residence"] if x["residence"] == y["residence"] else (
                    "unknown" if "unknown" in (x["residence"],y["residence"]) else
                    "A-resident-B-not-resident" if x["residence"]=="resident" else "A-not-resident-B-resident")
                splits[label].append(delta)
                if any(z["grade"]["correctness"] == "unknown" for z in (x,y)):
                    unknown_pairs += 1
                if any(z["grade"][k] == "pending-human" for z in (x, y) for k in ("correctness", "citation")):
                    outcomes["pending-human"] += 1
                else:
                    outcomes[f'A{int(x["grade"]["joint_pass"])}-B{int(y["grade"]["joint_pass"])}'] += 1
        pairs.append({"A": a, "B": b, "planned": 36, "outcomes": dict(outcomes),
            "unknown_answer_pairs": unknown_pairs,
            "B_minus_A": timing_stats(deltas),
            "residence_split": {k: timing_stats(v) for k, v in splits.items()}})
    return {"models": models, "pairs": pairs, "observed_measured": len(measured), "planned_measured": 108,
            "excluded_warmups": len(rows)-len(measured)}


def append_event(path, event):
    with path.open("ab") as stream:
        stream.write(encoded(event) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def do_call(out, row, req, q, deadline, api=http):
    slot = row["slot"]
    start_path, finish_path = out / f'{slot}.start.json', out / f'{slot}.finish.json'
    if start_path.exists() or finish_path.exists():
        raise RuntimeError("slot already attempted; no resend")
    remaining = deadline-time.monotonic()
    if remaining <= 0:
        raise TimeoutError("overall deadline")
    ps = api("/api/ps", timeout=min(10, remaining))
    resident = any(x.get("name") == row["model"] for x in ps.get("models", []))
    record = {**row, "started_at": now(), "request_sha256": sha(encoded(req)),
        "request_without_model_sha256": sha(encoded({k:v for k,v in req.items() if k != "model"})),
        "prompt_sha256": sha(req["prompt"].encode("utf-8")),
        "residence": "resident" if resident else "not-resident", "residence_before": ps,
        "cache_policy": "no resets; server default keep_alive; cached token count when supplied, otherwise unknown"}
    save(start_path, record)
    append_event(out / "ledger.jsonl", {"event": "start", "slot": slot, "at": record["started_at"]})
    started = time.perf_counter_ns()
    status, final, block = "environment-error", None, False
    response = {}
    try:
        response = api("/api/generate", req, timeout=min(180, max(.001, deadline-time.monotonic())))
        if not isinstance(response, dict):
            raise ValueError("invalid response envelope")
        text = response.get("response", "")
        if not isinstance(text, str):
            record.update({"response_text_sha256": sha(encoded(text)), "response_text_bytes": len(encoded(text))})
            raise ValueError("non-string response")
        record.update({"response_text_sha256": sha(text.encode("utf-8")), "response_text_bytes": len(text.encode("utf-8")),
            "reasoning_field_present": bool(response.get("thinking")),
            "response_model": response.get("model"), "done": response.get("done"), "done_reason": response.get("done_reason")})
        if response.get("model") != row["model"]:
            status, block = "model-mismatch", True
        elif response.get("error"):
            status, block = "API-rejection", True
        elif response.get("done_reason") == "length" or not response.get("done"):
            status = "truncated"
        else:
            final = parse_final(text)
            status = "complete" if final else "invalid-output"
        for key in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration", "prompt_eval_count", "prompt_eval_cached_count", "eval_count"):
            record[key] = response.get(key)
            if key.endswith("duration"):
                record[key+"_seconds"] = response.get(key)/1e9 if isinstance(response.get(key), (int,float)) else None
        # Only validated final answer fields survive; never save raw or thinking text.
        if final is not None:
            record["final"] = final
    except urllib.error.HTTPError as exc:
        status, block = "HTTP-rejection", True
        record["http_status"] = exc.code
    except (TimeoutError, socket.timeout):
        status, block = "timeout", True
    except (OSError, ValueError, RuntimeError) as exc:
        status, block = "environment-error", True
        record["error_type"] = type(exc).__name__
    record.update({"status": status, "finished_at": now(), "end_to_end_ns": time.perf_counter_ns()-started})
    record["end_to_end_seconds"] = record["end_to_end_ns"]/1e9
    record["grade"] = grade(q, final) if status == "complete" else grade(q, None)
    save(finish_path, record)
    append_event(out / "ledger.jsonl", {"event": "finish", "slot": slot, "at": record["finished_at"], "status": status})
    print(json.dumps({"slot": slot, "status": status, "seconds": record["end_to_end_seconds"]}), flush=True)
    return record, block


def report(out, p, result):
    summary = result["summary"]
    statuses = collections.Counter()
    for arm in summary["models"].values():
        statuses.update(arm["status"])
    residence_notes = []
    for name, arm in summary["models"].items():
        resident = arm["residence_split"]["resident"]
        residence_notes.append(f'{name} 已駐留 {resident["n"]}/36，該子集中位數 {resident["median_seconds"]} 秒')
    lines = ["# 三模型政策比較", "", "固定政策題、檢索片段和順序，分別核對正確性、引用與延遲。", "",
             "## 結果", "",
        f'觀察到 {summary["observed_measured"]}/108 個正式槽位與 {summary["excluded_warmups"]} 個排除的暖身。執行狀態：{result["state"]}。', "",
        "| 模型 | 完成 | 正確 | 引用支持 | 共同通過 | 中位端到端秒數（n） | 伺服器總秒數（n） |", "|---|---:|---:|---:|---:|---|---|" ]
    for name, m in summary["models"].items():
        latency = m["end_to_end"]
        client = round(latency["median_seconds"],2) if latency["n"] else None
        server = m["server_total"]
        lines.append(f'| {name} | {m["status"].get("complete",0)}/36 | {m["correctness"].get("correct",0)}/36 | {m["citation"].get("valid-support",0)}/36 | {m["joint_pass"]}/36 | {client} ({latency["n"]}) | {round(server["median_seconds"],3) if server["n"] else None} ({server["n"]}) |')
    lines += ["", "各模型的正確性與引用完整分類（分母均為 36）："]
    for name,m in summary["models"].items():
        lines += [f'- {name}：答案 {json.dumps(m["correctness"])}；回答型態 {json.dumps(m["answer_kind"])}；引用 {json.dumps(m["citation"])}；引用格式細項 {json.dumps(m["citation_anomalies"])}。', ""]
    lines += ["", "| A → B | 有效配對 | B–A 中位秒數 | IQR 秒數 | 共同通過結果計數 | 含未知答案配對（附註） |", "|---|---:|---:|---:|---|---:|"]
    for pair in summary["pairs"]:
        latency = pair["B_minus_A"]
        lines.append(f'| {pair["A"]} → {pair["B"]} | {latency["n"]}/36 | {round(latency["median_seconds"],2) if latency["n"] else None} | {round(latency["iqr_seconds"],2) if latency["n"] else None} | {json.dumps(pair["outcomes"])} | {pair["unknown_answer_pairs"]} |')
    lines += ["", "## 解讀與限制", "",
              "答案與引用分開核對，兩者都通過才列為共同通過。引用採精確識別碼比對。未知與待審另列。", "",
              "同題、同種子的有效配對才計算延遲差。載入與輸出長度也會影響延遲。重複題目僅供描述性比較。", "",
              "駐留狀況以呼叫時的記錄為準。駐留不代表快取命中。", *residence_notes, "",
              "僅將匿名問題與答案交給獨立評審，映射與私密資料留在本機。", "",
              f'狀態統計 {json.dumps(dict(statuses))}', "",
              f'停止原因 {result.get("blocker") or "無"}']
    (out / "report.zh-TW.md").write_text("\n".join(lines)+"\n", encoding="utf-8")


def run(out):
    p, template, fragments, source_identity = frozen()
    out = out.resolve()
    assert out.is_relative_to(BASE.parent / ".private-eval"), "output outside isolated artifact root"
    out.mkdir(parents=True, exist_ok=False)
    def hard_stop():
        try:
            save(out / "deadline.json", {"at": now(), "status": "hard-deadline", "pid": os.getpid()})
        finally:
            os._exit(124)
    watchdog = threading.Timer(10800, hard_stop)
    watchdog.daemon = True
    watchdog.start()
    git = ["git", "-c", f"safe.directory={BASE.parent.as_posix()}"]
    head = subprocess.check_output(git+["rev-parse", "HEAD"], cwd=BASE.parent, text=True).strip()
    assert subprocess.run(git+["merge-base", "--is-ancestor", p["source_candidate"], "HEAD"], cwd=BASE.parent).returncode == 0, "pinned source commit is not an ancestor"
    assert subprocess.run(git+["check-ignore", "-q", "--", out.relative_to(BASE.parent).as_posix()], cwd=BASE.parent).returncode == 0, "output must be ignored by Git"
    initial = identity(p)
    save(out / "initial.json", {"at": now(), "pid": os.getpid(), "python": sys.version,
         "platform": platform.platform(), "head": head, "policy_source_commit": p["source_candidate"], "source": source_identity, "identity": initial,
         "runner_sha256": sha(Path(__file__).read_bytes()),
         "client_clock": vars(time.get_clock_info("perf_counter")),
         "deadline_seconds": 10800, "per_call_seconds": 180, "schema": SCHEMA})
    rows, blocker = [], None
    planned = schedule(p)
    save(out / "planned.json", planned)
    print(json.dumps({"run_path": str(out), "pid": os.getpid(), "planned": len(planned)}), flush=True)
    deadline = time.monotonic()+10800
    try:
        q = p["questions"][0]
        for i, model in enumerate(p["models"]):
            row = {"slot": f'W-M{i+1}', "round": 0, "seed": 41, "question": q["id"], "model": model["tag"], "position": i+1, "warmup": True}
            result, block = do_call(out, row, request(p, row["model"], prompt_for(q,template,fragments),41), q, deadline)
            rows.append(result)
            if block:
                raise RuntimeError("warmup API/environment incompatibility: "+result["status"])
        for row in planned:
            # Fresh metadata/source checks detect mutation before each formal send.
            if identity(p) != initial or frozen()[3] != source_identity:
                raise RuntimeError("identity/source/runtime changed")
            q = next(q for q in p["questions"] if q["id"] == row["question"])
            result, block = do_call(out, row, request(p,row["model"],prompt_for(q,template,fragments),row["seed"]),q,deadline)
            rows.append(result)
            if block:
                raise RuntimeError("formal API/environment blockage: "+result["status"])
    except (Exception, KeyboardInterrupt) as exc:
        blocker = str(exc) if isinstance(exc, (RuntimeError, TimeoutError, AssertionError)) else type(exc).__name__
    try:
        final = identity(p)
        unchanged = final == initial and frozen()[3] == source_identity
    except Exception as exc:
        final, unchanged = {"error_type": type(exc).__name__}, False
    result = {"state": "complete" if len(rows) == 111 and unchanged and not blocker else "blocked",
              "blocker": blocker, "identity_unchanged": unchanged, "final_identity": final,
              "finished_at": now(), "summary": summarize(p, rows)}
    save(out / "result.json", result)
    save(out / "summary.json", result["summary"])
    save(out / "harness-summary.json", {"schema":"arcade-policy-harness/1", "provenance":{
        "runner_sha256":sha(Path(__file__).read_bytes()), "command":sys.argv,
        "source_commit":p["source_candidate"],"checkout_head":head,"inference_replayed":False},"summary":result["summary"]})
    blind, mapping = [], []
    blind_key = secrets.token_bytes(32)
    save(out / "blind-secret.json", {"key_hex":blind_key.hex(),"private":"never supply to graders"})
    for row in rows:
        if row["warmup"] or "final" not in row:
            continue
        blind_id = "B-"+hmac.new(blind_key,row["slot"].encode(),hashlib.sha256).hexdigest()[:24]
        q = next(q for q in p["questions"] if q["id"] == row["question"])
        blind.append({"blind_id": blind_id, "question": q["question"],
                      "excerpts": [{"id": key,"text": fragments[key]} for key in q["ordered_fragment_ids"]],
                      "final": row["final"], "expected": q["expected"], "valid_support": q["valid_support"]})
        mapping.append({"blind_id": blind_id, "slot": row["slot"], "automated_grade": row["grade"]})
    save(out / "blind-inputs.json", sorted(blind,key=lambda x:x["blind_id"]))
    save(out / "blind-map.json", mapping)
    report(out,p,result)
    print(json.dumps({"state":result["state"], "observed":result["summary"]["observed_measured"], "blocker":blocker}),flush=True)
    watchdog.cancel()
    return 0 if result["state"] == "complete" else 2


def self_check():
    import tempfile
    p, template, fragments, _ = frozen()
    plan = schedule(p)
    assert len(plan) == len({x["slot"] for x in plan}) == 108
    for q in p["questions"]:
        orders = [tuple(x["model"] for x in plan if x["round"] == r and x["question"] == q["id"]) for r in range(1,7)]
        assert len(set(orders)) == 6
        for a,b in itertools.combinations([m["tag"] for m in p["models"]],2):
            assert sum(order.index(a)<order.index(b) for order in orders) == 3
        reqs = [request(p,m["tag"],prompt_for(q,template,fragments),41) for m in p["models"]]
        assert len({sha(encoded({k:v for k,v in req.items() if k!="model"})) for req in reqs}) == 1
    q = p["questions"][0]
    assert grade(q,{"answer":"30 days", "citations":["ACME-L4"]})["joint_pass"]
    assert grade(q,{"answer":"Not 30 days, 180 days", "citations":["ACME-L4"]})["correctness"] == "pending-human"
    assert grade(q,{"answer":"30 days", "citations":["IKEA-L7"]})["citation"] == "bad-ID"
    assert grade(q,{"answer":"30 days", "citations":[]})["citation"] == "missing"
    assert grade(p["questions"][1],{"answer":"receipt", "citations":["ACME-L5"]})["citation"] == "unsupported-claim"
    assert parse_final('{"answer":"<think>secret</think>","citations":[]}') is None
    assert parse_final('not json') is None
    calls = []
    def stub(route, body=None, timeout=30):
        if route == "/api/ps": return {"models": []}
        calls.append(body)
        return {"model":body["model"],"done":True,"done_reason":"stop","response":'{"answer":"30 days","citations":["ACME-L4"]}',"thinking":"NEVER_SAVE_THIS", "total_duration":2_000_000_000}
    with tempfile.TemporaryDirectory() as temp:
        out=Path(temp)
        row=plan[0]
        req=request(p,row["model"],prompt_for(q,template,fragments),41)
        result,_=do_call(out,row,req,q,time.monotonic()+10,stub)
        assert result["total_duration_seconds"] == 2
        try: do_call(out,row,req,q,time.monotonic()+10,stub)
        except RuntimeError: pass
        else: raise AssertionError("duplicate sent")
        assert len(calls)==1 and "NEVER_SAVE_THIS" not in "".join(f.read_text() for f in out.iterdir())
        other={**result,"model":p["models"][1]["tag"],"slot":"other","request_without_model_sha256":"different"}
        assert summarize(p,[result,other])["pairs"][0]["outcomes"]["protocol-mismatch"]==1
        other.update({"request_without_model_sha256":result["request_without_model_sha256"], "grade":{"correctness":"unknown","citation":"missing","joint_pass":False}})
        paired=summarize(p,[result,other])["pairs"][0]
        assert paired["outcomes"]["A1-B0"]==1 and paired["unknown_answer_pairs"]==1
        other["grade"]={"correctness":"pending-human","citation":"pending-human","joint_pass":False}
        assert summarize(p,[result,other])["pairs"][0]["outcomes"]["pending-human"]==1
        def failed(route,body=None,timeout=30):
            if route == "/api/ps": return {"models": []}
            raise TimeoutError()
        fail,_=do_call(out,plan[1],req,q,time.monotonic()+10,failed)
        assert fail["status"]=="timeout" and (out/(plan[1]["slot"]+".start.json")).exists()
        summary=summarize(p,[result,fail])
        assert summary["pairs"][0]["B_minus_A"]["n"]==0
        assert summary["models"][row["model"]]["end_to_end"]["n"]==1
    print("self-check: PASS (no inference)")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-check",action="store_true")
    mode.add_argument("--run",type=Path,metavar="NEW_ARTIFACT_DIRECTORY")
    args=parser.parse_args()
    if args.self_check: self_check()
    else: sys.exit(run(args.run))
