"""Frozen A-141 local policy-QA inputs. No historical batch imports."""
import hashlib
import json
import re


class Refusal(ValueError):
    pass


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def validate(m):
    required = {"schema", "batch_id", "synthetic", "mode", "phase", "round", "candidate_id",
                "endpoint", "git_sha", "models", "seeds", "parameters", "corpus_sha256",
                "holdout_sha256", "scorer", "templates", "candidate_order", "questions",
                "budget", "authorization"}
    if set(m) != required or m["schema"] != "a141-local-manifest/1":
        raise Refusal("Manifest fields/schema differ from the frozen contract")
    if m["synthetic"] is not True or m["mode"] != "normal-policy-qa-fixture":
        raise Refusal("Live execution requires an independently verified isolation backend; unavailable")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", m["batch_id"]):
        raise Refusal("Invalid batch identity")
    if not re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", m["endpoint"]):
        raise Refusal("Only an exact IPv4 loopback endpoint is permitted")
    if not 1 <= int(m["endpoint"].rsplit(":", 1)[1]) <= 65535:
        raise Refusal("Invalid port")
    if m["phase"] not in ("development", "holdout", "warmup", "diagnostic"):
        raise Refusal("Unregistered phase")
    if type(m["round"]) is not int or not 1 <= m["round"] <= 3:
        raise Refusal("Invalid round")
    if m["phase"] == "holdout" and m["round"] != 1:
        raise Refusal("Holdout opens once")
    if len(m["seeds"]) != 2 or len(set(m["seeds"])) != 2 or any(type(s) is not int for s in m["seeds"]):
        raise Refusal("Exactly two distinct integer seeds required")
    if set(m["models"]) != {"tested", "proposer"}:
        raise Refusal("Exactly the tested/proposer roles are required")
    for role, name in (("tested", "bonsai-2:9b"), ("proposer", "llama3.2:3b")):
        model = m["models"][role]
        if set(model) != {"name", "digest"} or model["name"] != name or not re.fullmatch(r"[0-9a-f]{64}", model["digest"]):
            raise Refusal("Model role/name/digest mismatch")
    for key in ("corpus_sha256", "holdout_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", m[key]):
            raise Refusal("Missing material fingerprint")
    if not re.fullmatch(r"[0-9a-f]{40}", m["git_sha"]) or set(m["scorer"]) != {"version", "sha256"} or not re.fullmatch(r"[0-9a-f]{64}", m["scorer"]["sha256"]):
        raise Refusal("Missing source/scorer identity")
    candidates = m["candidate_order"]
    if not 1 <= len(candidates) <= 3 or len(set(candidates)) != len(candidates) or "baseline" in candidates:
        raise Refusal("One to three unique preapproved candidates required")
    if set(m["templates"]) != {"baseline", *candidates} or m["candidate_id"] not in candidates:
        raise Refusal("Unregistered candidate/template")
    if any(not isinstance(t, str) or not t.strip() for t in m["templates"].values()):
        raise Refusal("Empty template")
    parameters = m["parameters"]
    if not isinstance(parameters, dict) or not {"temperature", "num_predict"} <= set(parameters) or set(parameters) - {"temperature", "num_predict", "top_p", "top_k", "repeat_penalty"}:
        raise Refusal("Only registered decoding parameters are permitted")
    if any(type(v) not in (int, float) for v in parameters.values()) or parameters["temperature"] < 0 or type(parameters["num_predict"]) is not int or not 1 <= parameters["num_predict"] <= 4096:
        raise Refusal("Invalid decoding bounds")
    n = 12 if m["phase"] == "holdout" else 6
    if len(m["questions"]) != n or len({q["id"] for q in m["questions"]}) != n:
        raise Refusal("Wrong question count/duplicate identity")
    for q in m["questions"]:
        if set(q) != {"id", "question", "fragments"} or not all(isinstance(q[k], str) and q[k].strip() for k in ("id", "question")):
            raise Refusal("Question contains unauthorized fields or empty content")
        fragments = q["fragments"]
        if not fragments or len({f["id"] for f in fragments}) != len(fragments):
            raise Refusal("Missing or duplicate fragments")
        for f in fragments:
            if set(f) != {"id", "text"} or not all(isinstance(v, str) and v.strip() for v in f.values()):
                raise Refusal("Invalid fragment")
    if m["corpus_sha256"] != digest([q["fragments"] for q in m["questions"]]):
        raise Refusal("Ordered fragment corpus fingerprint differs")
    b = m["budget"]
    if set(b) != {"per_request_seconds", "batch_seconds", "max_formal", "max_attempts"} or any(type(v) is not int or v <= 0 for v in b.values()):
        raise Refusal("Invalid frozen budget")
    if b["per_request_seconds"] > 180 or b["max_formal"] > 120 or b["max_attempts"] > 2:
        raise Refusal("Protocol budget exceeded")
    if set(m["authorization"]) != {"actor", "scope"} or m["authorization"]["scope"] != "synthetic-local-only" or not m["authorization"]["actor"]:
        raise Refusal("Missing synthetic authorization")
    encoded(m)
    return m


def schedule(m):
    validate(m)
    slots = []
    for q in m["questions"]:
        for seed_index, seed in enumerate(m["seeds"]):
            arms = ("baseline", "candidate") if seed_index == 0 else ("candidate", "baseline")
            for arm in arms:
                template = "baseline" if arm == "baseline" else m["candidate_id"]
                slots.append({
                    "slot_index": len(slots), "slot_id": f"{len(slots):04d}",
                    "question_id": q["id"], "seed": seed, "arm": arm,
                    "template_id": template, "template_sha256": digest(m["templates"][template]),
                    "endpoint": m["endpoint"], **m["models"]["tested"],
                    "messages": [{"role": "system", "content": m["templates"][template]},
                                 {"role": "user", "content": encoded({"question": q["question"], "fragments": q["fragments"]}).decode("utf-8")}],
                    "options": {**m["parameters"], "seed": seed},
                })
    return slots
