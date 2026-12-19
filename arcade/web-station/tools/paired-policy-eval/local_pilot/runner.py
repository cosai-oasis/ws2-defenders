"""A-141 paired runner: explicit synthetic preflight, immutable keyed receipts."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import socket
import time
import urllib.error
import urllib.request

try:
    from .manifest import Refusal, digest, encoded, schedule, validate
except ImportError:
    from manifest import Refusal, digest, encoded, schedule, validate


class Interrupted(RuntimeError):
    pass


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Refusal("Duplicate JSON key")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def save_new(path, value):
    with Path(path).open("xb") as stream:
        stream.write(encoded(value))
        stream.flush()
        os.fsync(stream.fileno())


class FakeTransport:
    """Fixed data-only test transport; it never executes a supplied callback/code."""
    def __init__(self, manifest, *, timeout_slots=()):
        self.models = copy.deepcopy(manifest["models"])
        self.endpoint = manifest["endpoint"]
        self.timeout_slots = set(timeout_slots)
        self.requests = []

    def verify(self, m):
        if self.endpoint != m["endpoint"] or self.models != m["models"]:
            raise Refusal("Endpoint, model or digest mismatch")
        return "a141-fixture/1"

    def generate(self, request, timeout):
        self.requests.append(copy.deepcopy(request))
        return {"model": request["name"], "done": True, "status": "timeout" if request["slot_index"] in self.timeout_slots and sum(r["slot_id"] == request["slot_id"] for r in self.requests) == 1 else "ok",
                "answer": "7 days [P0]", "cost": {"requests": 1, "tokens": None}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Refusal("Redirects forbidden")


class LoopbackTransport:
    """Fixed Ollama paths, no proxies/redirects. Live OS preflight is not implemented."""
    def __init__(self, manifest):
        validate(manifest)
        self.endpoint = manifest["endpoint"]
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _json(self, path, timeout, data=None):
        request = urllib.request.Request(self.endpoint + path, data=None if data is None else encoded(data), headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=timeout) as response:
            raw = response.read(1_048_577)
        if len(raw) > 1_048_576:
            raise Refusal("Response exceeds the local fixture limit")
        return json.loads(raw)

    def verify(self, m):
        if self.endpoint != m["endpoint"]:
            raise Refusal("Wrong endpoint")
        tags = self._json("/api/tags", min(10, m["budget"]["per_request_seconds"]))
        # A normal Ollama service cannot be mistaken for the approved synthetic fixture.
        if tags.get("service_version") != "a141-fixture/1":
            raise Refusal("No supported live isolation proof; synthetic fixture required")
        for model in m["models"].values():
            matches = [x for x in tags.get("models", []) if x.get("name") == model["name"]]
            if len(matches) != 1 or matches[0].get("digest") != model["digest"]:
                raise Refusal("Installed model/digest differs")
        return tags["service_version"]

    def generate(self, request, timeout):
        try:
            response = self._json("/api/chat", timeout, {"model": request["name"], "messages": request["messages"],
                                                       "stream": False, "options": request["options"]})
        except urllib.error.URLError as error:
            if not isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise
            return {"model": request["name"], "done": False, "status": "timeout", "answer": "", "cost": {"requests": 1, "tokens": None}}
        except (TimeoutError, socket.timeout):
            return {"model": request["name"], "done": False, "status": "timeout", "answer": "", "cost": {"requests": 1, "tokens": None}}
        if response.get("model") != request["name"] or response.get("done") is not True:
            raise Refusal("Returned model/completion differs")
        answer = response.get("message", {}).get("content")
        if not isinstance(answer, str):
            raise Refusal("Missing final answer")
        return {"model": response["model"], "done": True, "status": "ok", "answer": answer,
                "cost": {"requests": 1, "tokens": response.get("eval_count")}}


class Proposer:
    """Closed data vocabulary: no prompt, file, process, network or holdout access."""
    def __init__(self, manifest, tested=()):
        candidates = validate(manifest)["candidate_order"]
        if len(set(tested)) != len(tested) or set(tested) - set(candidates):
            raise Refusal("Unknown or duplicate tested candidate")
        self.tested = set(tested)
        self.remaining = tuple(x for x in candidates if x not in tested)

    def public_view(self):
        return {"candidate_ids": list(self.remaining), "stop": True}

    def choose(self, development_counts, choice):
        if any(k not in {"baseline", *self.tested} or type(v) is not int or not 0 <= v <= 6 for k, v in development_counts.items()):
            raise Refusal("Only registered development counts are permitted")
        if choice == "stop":
            return None
        if choice not in self.remaining:
            raise Refusal("Only an untested preapproved candidate ID or stop is permitted")
        self.remaining = tuple(x for x in self.remaining if x != choice)
        self.tested.add(choice)
        return choice


def read_receipts(output):
    return [load(p) for p in sorted((Path(output) / "receipts").glob("*.json"))]


def summarize(m, receipts):
    primary = [r for r in receipts if r["attempt"] == 1]
    formal = m["phase"] in ("development", "holdout")
    return {"schema": "a141-run-summary/1", "mode": m["mode"], "phase": m["phase"],
            "manifest_sha256": digest(m), "planned": len(schedule(m)), "pairs": len(schedule(m)) // 2,
            "formal_planned": len(schedule(m)) if formal else 0, "committed": len(primary),
            "failed": sum(r["status"] != "ok" for r in primary), "attempts": len(receipts),
            "cost": {"requests": sum(r["cost"]["requests"] for r in receipts),
                     "elapsed_ns": sum(r["elapsed_ns"] or 0 for r in receipts),
                     "unknown_timings": sum(r["elapsed_ns"] is None for r in receipts)},
            "stage_counts": {stage: len(receipts) if m["phase"] == stage else 0 for stage in ("development", "holdout", "warmup", "proposal", "diagnostic")}}


def run(manifest, output, transport, *, clock=time.perf_counter_ns, interrupt=None, retry=None, reconcile_unknown=None):
    validate(manifest)
    output = Path(output)
    if output.resolve() != output.absolute() or any(p.is_symlink() for p in (output, *output.parents)):
        raise Refusal("Symlink output is forbidden")
    # This is cooperating-writer exclusion, not an OS security boundary.
    output.mkdir(parents=True, exist_ok=True)
    lock = output / ".running"
    try:
        lock.mkdir()
    except FileExistsError:
        raise Refusal("Run ownership unsettled; prove stopped writers before recovery") from None
    try:
        return _run(manifest, output, transport, clock=clock, interrupt=interrupt, retry=retry, reconcile_unknown=reconcile_unknown)
    finally:
        lock.rmdir()


def _receipt(m, request, start, response, service, sequence, ended):
    status = response["status"]
    elapsed = None if ended is None else ended - start["started_ns"]
    if elapsed is not None and elapsed > m["budget"]["per_request_seconds"] * 1_000_000_000:
        status = "timeout"
    answer = response["answer"] if status == "ok" else ""
    return {**start, "schema": "a141-receipt/1", "batch_id": m["batch_id"], "round": m["round"],
            "mode": m["mode"], "phase": m["phase"], "slot_id": request["slot_id"],
            "question_id": request["question_id"], "arm": request["arm"], "seed": request["seed"],
            "template_id": request["template_id"], "template_sha256": request["template_sha256"],
            "model": m["models"]["tested"], "actual_model": response["model"], "service_version": service,
            "sequence": sequence, "status": status, "ended_ns": ended, "elapsed_ns": elapsed,
            "clock": "monotonic_ns", "authorization": m["authorization"],
            "visibility": "harness-synthetic-local", "answer": answer,
            "evidence_sha256": hashlib.sha256(answer.encode()).hexdigest(), "cost": response["cost"]}


def _run(manifest, output, transport, *, clock, interrupt, retry, reconcile_unknown):
    m = copy.deepcopy(validate(manifest))
    slots = schedule(m)
    if m["phase"] in ("development", "holdout") and len(slots) > m["budget"]["max_formal"]:
        raise Refusal("Formal answer budget exceeded")
    service = transport.verify(m)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "manifest.json"
    if manifest_path.exists():
        if manifest_path.read_bytes() != encoded(m):
            raise Refusal("Immutable manifest conflict; use a new batch directory")
    else:
        if any(p.name != ".running" for p in output.iterdir()):
            raise Refusal("New batch requires an empty directory")
        save_new(manifest_path, m)
    for name in ("starts", "responses", "receipts", "indexes", "conflicts"):
        if (output / name).is_symlink() or (output / name).resolve() != (output / name).absolute():
            raise Refusal("Symlink record directory is forbidden")
        (output / name).mkdir(exist_ok=True)
    manifest_hash = digest(m)
    def conflict(reason, key):
        save_new(output / "conflicts" / f"{time.time_ns()}.json", {"reason": reason, "key": key})
        raise Refusal(reason)
    def snapshot(stage, reconciled=()):
        committed = read_receipts(output)
        pending = []
        for p in sorted((output / "starts").glob("*.json")):
            if not (output / "receipts" / p.name).exists():
                response_path = output / "responses" / p.name
                pending.append({"key": p.name, "state": "response" if response_path.exists() else "started",
                                "start_sha256": digest(load(p)),
                                "response_sha256": digest(load(response_path)) if response_path.exists() else None})
        save_new(output / "indexes" / f"{len(list((output / 'indexes').glob('*.json'))):04d}.json",
                 {"stage": stage, "manifest_sha256": manifest_hash,
                  "committed": [{"slot_id": r["slot_id"], "attempt": r["attempt"], "sha256": digest(r)} for r in committed],
                  "pending": pending, "reconciled": list(reconciled), "cost": summarize(m, committed)["cost"]})
    snapshot("pre-reconcile")
    # Reconcile every existing submitted key before sending anything, including unknowns.
    starts = {p.name for p in (output / "starts").glob("*.json")}
    for folder in ("responses", "receipts"):
        if {p.name for p in (output / folder).glob("*.json")} - starts:
            conflict("Orphan response/receipt key", folder)
    matched_unknown = False
    reconciled = []
    for start_path in sorted((output / "starts").glob("*.json")):
        start = load(start_path)
        index = start.get("slot_index")
        if type(index) is not int or not 0 <= index < len(slots):
            conflict("Unknown persisted slot", start_path.name)
        if start.get("manifest_sha256") != manifest_hash or start.get("request_sha256") != digest(slots[index]):
            conflict("Persisted request conflicts with the frozen plan", start_path.name)
        attempt = start.get("attempt")
        if type(attempt) is not int or not 1 <= attempt <= m["budget"]["max_attempts"] or start_path.name != f"{index:04d}-attempt-{attempt}.json":
            conflict("Invalid persisted attempt/key", start_path.name)
        response_path = output / "responses" / start_path.name
        if not response_path.exists():
            if reconcile_unknown != f"{index:04d}" or (output / "receipts" / start_path.name).exists():
                conflict("Unknown response: reconcile the backend before any resend", start_path.name)
            # Explicit conservative reconciliation never asserts success or sends a request.
            response = _receipt(m, slots[index], start,
                                {"status": "unknown", "answer": "", "model": None,
                                 "cost": {"requests": 1, "tokens": None, "basis": "upper-bound"}},
                                service, len(read_receipts(output)) + 1, None)
            response["reconciliation"] = "operator-marked-unknown-failure-no-resend"
            save_new(response_path, response)
            matched_unknown = True
        response = load(response_path)
        if response.get("request_sha256") != start["request_sha256"] or response.get("manifest_sha256") != manifest_hash:
            conflict("Response fingerprint conflict", start_path.name)
        if response.get("slot_id") != f"{index:04d}" or response.get("attempt") != attempt or response.get("evidence_sha256") != hashlib.sha256(response.get("answer", "").encode()).hexdigest():
            conflict("Response identity/evidence conflict", start_path.name)
        receipt_path = output / "receipts" / start_path.name
        if receipt_path.exists():
            if receipt_path.read_bytes() != encoded(response):
                conflict("Committed receipt conflicts with the durable response", start_path.name)
        else:
            save_new(receipt_path, response)
            reconciled.append(start_path.name)
    if reconcile_unknown is not None and not matched_unknown:
        raise Refusal("No unresolved unknown key matches the reconciliation request")
    receipts = read_receipts(output)
    snapshot("post-reconcile", reconciled)
    work = [(slot, 1) for slot in slots if not any(r["slot_id"] == slot["slot_id"] and r["attempt"] == 1 for r in receipts)]
    if retry is not None:
        existing = [r for r in receipts if r["slot_id"] == retry]
        if not existing or existing[0]["status"] == "ok" or len(existing) >= m["budget"]["max_attempts"]:
            raise Refusal("Retry requires a failed primary and remaining frozen attempts")
        work.append((slots[int(retry)], len(existing) + 1))
    batch_start = clock()
    spent = sum(r["elapsed_ns"] if r["elapsed_ns"] is not None else m["budget"]["per_request_seconds"] * 1_000_000_000 for r in receipts)
    for request, attempt in work:
        if spent + clock() - batch_start >= m["budget"]["batch_seconds"] * 1_000_000_000:
            raise Refusal("Frozen batch time budget exhausted")
        transport.verify(m)
        key = f"{request['slot_id']}-attempt-{attempt}.json"
        began = clock()
        start = {"slot_index": request["slot_index"], "attempt": attempt, "started_ns": began,
                 "request_sha256": digest(request), "manifest_sha256": manifest_hash}
        save_new(output / "starts" / key, start)
        try:
            if interrupt == "after_start":
                raise Interrupted("Synthetic interruption after start")
            response = transport.generate(copy.deepcopy(request), m["budget"]["per_request_seconds"])
            if interrupt == "after_send":
                raise Interrupted("Synthetic interruption after send before durable response")
            ended = clock()
            if ended < began:
                raise Refusal("Monotonic clock moved backwards")
            transport.verify(m)
            if response.get("model") != request["name"]:
                raise Refusal("Returned model differs from frozen request")
            status = response.get("status")
            if status not in ("ok", "timeout") or (status == "ok" and response.get("done") is not True):
                raise Refusal("Invalid transport completion")
        except Exception as error:
            save_new(output / "conflicts" / f"{time.time_ns()}.json",
                     {"key": key, "reason_type": type(error).__name__, "request_sha256": start["request_sha256"],
                      "elapsed_ns": max(0, clock() - began), "cost": {"requests": 1, "basis": "upper-bound"}})
            raise
        receipt = _receipt(m, request, start, response, service, len(receipts) + 1, ended)
        save_new(output / "responses" / key, receipt)
        if interrupt == "before_commit":
            raise Interrupted("Synthetic interruption before receipt commit")
        save_new(output / "receipts" / key, receipt)
        receipts.append(receipt)
        if interrupt == "after_commit":
            raise Interrupted("Synthetic interruption after receipt commit")
    return summarize(m, receipts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--transport", choices=("fake",), required=True)
    parser.add_argument("--retry")
    parser.add_argument("--reconcile-unknown")
    args = parser.parse_args(argv)
    try:
        m = validate(load(args.manifest))
        print(json.dumps(run(m, args.run, FakeTransport(m), retry=args.retry, reconcile_unknown=args.reconcile_unknown), sort_keys=True))
        return 0
    except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
        # Never echo submitted question/answer content, endpoint credentials or raw errors.
        print(json.dumps({"status": "refused", "error_type": type(error).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
