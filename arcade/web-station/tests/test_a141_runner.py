"""A-141 AC04–06: disposable synthetic data; no model inference."""
import copy
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOL = Path(__file__).resolve().parents[1] / "tools" / "paired-policy-eval"
sys.path.insert(0, str(TOOL / "local_pilot"))
import manifest
import runner


def fixture():
    m = {
        "schema": "a141-local-manifest/1", "batch_id": "synthetic-batch",
        "synthetic": True, "mode": "normal-policy-qa-fixture",
        "phase": "development", "round": 1, "candidate_id": "cite-1",
        "endpoint": "http://127.0.0.1:11434", "git_sha": "a" * 40,
        "models": {"tested": {"name": "bonsai-2:9b", "digest": "a" * 64},
                   "proposer": {"name": "llama3.2:3b", "digest": "b" * 64}},
        "seeds": [41, 42], "parameters": {"temperature": 0, "num_predict": 64},
        "corpus_sha256": "c" * 64, "holdout_sha256": "d" * 64,
        "scorer": {"version": "a141-score/1", "sha256": "e" * 64},
        "templates": {"baseline": "Answer using the supplied policy.",
                      "cite-1": "Answer with a supporting citation.",
                      "cite-2": "Include the supporting policy ID."},
        "candidate_order": ["cite-1", "cite-2"],
        "questions": [{"id": f"dev-{i}", "question": f"Synthetic policy question {i}?",
                       "fragments": [{"id": f"P{i}", "text": "Synthetic policy permits 7 days."}]}
                      for i in range(6)],
        "budget": {"per_request_seconds": 180, "batch_seconds": 3600,
                   "max_formal": 120, "max_attempts": 2},
        "authorization": {"actor": "synthetic-harness", "scope": "synthetic-local-only"},
    }
    m["corpus_sha256"] = manifest.digest([q["fragments"] for q in m["questions"]])
    return m


class Clock:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1_000_000
        return self.n


class Acceptance(unittest.TestCase):
    def test_schedule(self):
        m = fixture()
        with tempfile.TemporaryDirectory() as td:
            transport = runner.FakeTransport(m)
            result = runner.run(m, Path(td) / "run", transport, clock=Clock())
            self.assertEqual((result["planned"], result["pairs"], result["committed"]), (24, 12, 24))
            requests = transport.requests
            self.assertEqual(len(requests), 24)
            self.assertEqual([r["arm"] for r in requests[:4]], ["baseline", "candidate", "candidate", "baseline"])
            self.assertEqual({r["seed"] for r in requests}, {41, 42})
            for request in requests:
                expected = manifest.schedule(m)[request["slot_index"]]
                self.assertEqual(request, expected)
                self.assertEqual(len(request["messages"]), 2)
                self.assertNotIn("previous", json.dumps(request))
            original = (Path(td) / "run" / "manifest.json").read_bytes()
            runner.run(m, Path(td) / "run", transport, clock=Clock())
            self.assertEqual(len(transport.requests), 24)
            self.assertEqual(original, (Path(td) / "run" / "manifest.json").read_bytes())
            changed = copy.deepcopy(m)
            changed["parameters"]["temperature"] = 1
            with self.assertRaises(runner.Refusal):
                runner.run(changed, Path(td) / "run", transport)
            input_path = Path(td) / "input.json"
            cli_m = copy.deepcopy(m)
            for q in cli_m["questions"]:
                q["fragments"] = [{"text": f["text"], "id": f["id"]} for f in q["fragments"]]
            input_path.write_text(json.dumps(cli_m), encoding="utf-8")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(runner.main(["--manifest", str(input_path), "--run", str(Path(td) / "cli"), "--transport", "fake"]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["formal_planned"], 24)
            canonical_plan = manifest.schedule(runner.load(Path(td) / "cli" / "manifest.json"))
            self.assertEqual(manifest.digest(cli_m), manifest.digest(m))
            for i, request in enumerate(canonical_plan):
                start = runner.load(Path(td) / "cli" / "starts" / f"{i:04d}-attempt-1.json")
                self.assertEqual(manifest.digest(request), start["request_sha256"])
            runner.run(runner.load(Path(td) / "cli" / "manifest.json"), Path(td) / "cli", runner.FakeTransport(m), clock=Clock())
            separate = copy.deepcopy(m)
            separate["phase"] = "warmup"
            warmup = runner.run(separate, Path(td) / "warmup", runner.FakeTransport(separate), clock=Clock())
            self.assertEqual((warmup["formal_planned"], warmup["stage_counts"]["warmup"]), (0, 24))
            separate["phase"] = "proposal"
            with self.assertRaises(runner.Refusal):
                runner.run(separate, Path(td) / "proposal", runner.FakeTransport(separate))
        for field in ("endpoint", "model", "digest"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as td:
                transport = runner.FakeTransport(m)
                if field == "endpoint":
                    transport.endpoint = "http://127.0.0.1:11435"
                elif field == "model":
                    transport.models["tested"]["name"] = "unapproved-model"
                else:
                    transport.models["tested"]["digest"] = "f" * 64
                with self.assertRaises(runner.Refusal):
                    runner.run(m, Path(td) / "run", transport)
                self.assertEqual(transport.requests, [])
        with tempfile.TemporaryDirectory() as td:
            # A correct preflight does not excuse a different returned model.
            class WrongReturnedModel(runner.FakeTransport):
                def generate(self, request, timeout):
                    result = super().generate(request, timeout)
                    result["model"] = "unapproved-model"
                    return result
            with self.assertRaises(runner.Refusal):
                runner.run(m, Path(td) / "run", WrongReturnedModel(m))
            self.assertEqual(list((Path(td) / "run" / "receipts").glob("*.json")), [])
            self.assertTrue(list((Path(td) / "run" / "conflicts").glob("*.json")))

    def test_resume(self):
        m = fixture()
        for point in ("before_commit", "after_commit"):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "run"
                transport = runner.FakeTransport(m, timeout_slots=[1])
                with self.assertRaises(runner.Interrupted):
                    runner.run(m, path, transport, clock=Clock(), interrupt=point)
                saved = {p.name: p.read_bytes() for p in (path / "receipts").glob("*.json")}
                result = runner.run(m, path, transport, clock=Clock())
                self.assertEqual(result["planned"], 24)
                self.assertEqual(result["failed"], 1)
                self.assertEqual(len(transport.requests), 24)
                indexes = [runner.load(p) for p in sorted((path / "indexes").glob("*.json"))]
                self.assertEqual(len(indexes), 4)
                before, after = indexes[-2:]
                self.assertEqual((before["stage"], after["stage"]), ("pre-reconcile", "post-reconcile"))
                if point == "before_commit":
                    self.assertEqual((before["committed"], len(before["pending"])), ([], 1))
                    self.assertEqual(before["pending"][0]["state"], "response")
                    self.assertEqual(after["reconciled"], ["0000-attempt-1.json"])
                    self.assertEqual(len(after["committed"]), 1)
                else:
                    self.assertEqual((len(before["committed"]), before["pending"], after["reconciled"]), (1, [], []))
                for name, data in saved.items():
                    self.assertEqual(data, (path / "receipts" / name).read_bytes())
                receipts = runner.read_receipts(path)
                timeout = next(r for r in receipts if r["status"] == "timeout")
                runner.run(m, path, transport, clock=Clock(), retry=timeout["slot_id"])
                receipts = runner.read_receipts(path)
                self.assertEqual(len(receipts), 25)
                self.assertEqual([r["status"] for r in receipts if r["slot_id"] == timeout["slot_id"]], ["timeout", "ok"])
                self.assertEqual(runner.summarize(m, receipts)["failed"], 1)
                for r in receipts:
                    for key in ("mode", "phase", "arm", "template_sha256", "model", "seed",
                                "elapsed_ns", "authorization", "request_sha256", "manifest_sha256",
                                "attempt", "sequence", "cost", "clock"):
                        self.assertIn(key, r)
                # Unknown send without a durable response must not be sent a second time.
                victim = path / "responses" / "0000-attempt-1.json"
                victim.unlink()
                with self.assertRaises(runner.Refusal):
                    runner.run(m, path, transport, clock=Clock())
        for point in ("after_start", "after_send"):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "run"
                transport = runner.FakeTransport(m)
                with self.assertRaises(runner.Interrupted):
                    runner.run(m, path, transport, clock=Clock(), interrupt=point)
                self.assertFalse(list((path / "responses").glob("*.json")))
                self.assertTrue(list((path / "conflicts").glob("*.json")))
                with self.assertRaises(runner.Refusal):
                    runner.run(m, path, transport, clock=Clock())
                result = runner.run(m, path, transport, clock=Clock(), reconcile_unknown="0000")
                self.assertEqual((result["committed"], result["failed"], result["planned"]), (24, 1, 24))
                self.assertEqual(len(transport.requests), 23 if point == "after_start" else 24)
                before, after = [runner.load(p) for p in sorted((path / "indexes").glob("*.json"))][-2:]
                self.assertEqual((before["pending"][0]["state"], before["committed"]), ("started", []))
                self.assertEqual(after["reconciled"], ["0000-attempt-1.json"])
                self.assertEqual((len(after["committed"]), after["pending"]), (1, []))
                unknown = runner.read_receipts(path)[0]
                self.assertEqual((unknown["status"], unknown["answer"], unknown["elapsed_ns"]), ("unknown", "", None))
                result = runner.run(m, path, transport, clock=Clock(), retry="0000")
                self.assertEqual((result["failed"], result["attempts"]), (1, 25))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "run"
            runner.run(m, path, runner.FakeTransport(m), clock=Clock())
            receipt = path / "receipts" / "0000-attempt-1.json"
            data = json.loads(receipt.read_text())
            data["request_sha256"] = "f" * 64
            receipt.write_text(json.dumps(data))
            with self.assertRaises(runner.Refusal):
                runner.run(m, path, runner.FakeTransport(m))
            self.assertTrue(list((path / "conflicts").glob("*.json")))

    def test_isolation(self):
        m = fixture()
        with tempfile.TemporaryDirectory() as td:
            secret = Path(td) / "sealed.json"
            secret.write_text("SYNTHETIC-SEALED-ANSWER-DO-NOT-DISCLOSE")
            capability = runner.Proposer(m, ["cite-1"])
            self.assertEqual(capability.choose({"baseline": 3, "cite-1": 4}, "cite-2"), "cite-2")
            with self.assertRaises(runner.Refusal):
                capability.choose({}, "cite-2")
            for operation in ("read_file", "http", "subprocess", "prompt", "holdout", "cite-1", str(secret)):
                with self.assertRaises(runner.Refusal):
                    capability.choose({}, operation)
            with self.assertRaises(runner.Refusal):
                capability.choose({"holdout_answer": secret.read_text()}, "cite-2")
            self.assertNotIn("SYNTHETIC-SEALED", json.dumps(capability.public_view()))
            live = copy.deepcopy(m)
            live["synthetic"] = False
            live["preflight"] = {"isolation_verified": True}
            with self.assertRaises(runner.Refusal):
                runner.run(live, Path(td) / "live", runner.FakeTransport(m))
            self.assertFalse((Path(td) / "live").exists())
            observed = []
            fault = {"kind": None}
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    tags = {"service_version": "a141-fixture/1", "models": [
                        {"name": x["name"], "digest": x["digest"]} for x in m["models"].values()]}
                    if fault["kind"] == "digest":
                        tags["models"][0]["digest"] = "f" * 64
                    if fault["kind"] == "name":
                        tags["models"][0]["name"] = "unapproved-model"
                    if fault["kind"] == "duplicate":
                        tags["models"].append(tags["models"][0])
                    if fault["kind"] == "ordinary-ollama":
                        del tags["service_version"]
                    self.wfile.write(json.dumps(tags).encode())

                def do_POST(self):
                    request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    observed.append(request)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"model": request["model"], "done": True,
                                                 "message": {"content": "7 days [P0]"}}).encode())
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                m["endpoint"] = f"http://127.0.0.1:{server.server_port}"
                result = runner.run(m, Path(td) / "http", runner.LoopbackTransport(m), clock=Clock())
                self.assertEqual(result["committed"], 24)
                self.assertEqual(len(observed), 24)
                self.assertTrue(all(len(r["messages"]) == 2 for r in observed))
                for i, request in enumerate(observed):
                    expected = manifest.schedule(m)[i]
                    self.assertEqual(request, {"model": expected["name"], "messages": expected["messages"],
                                               "stream": False, "options": expected["options"]})
                self.assertNotIn(secret.read_text(), json.dumps(observed))
                self.assertNotIn(secret.read_text(), json.dumps(result))
                for kind in ("digest", "name", "duplicate", "ordinary-ollama", "endpoint"):
                    with self.subTest(kind=kind):
                        observed.clear()
                        fault["kind"] = kind
                        transport = runner.LoopbackTransport(m)
                        if kind == "endpoint":
                            transport.endpoint = "http://127.0.0.1:1"
                        target = Path(td) / kind
                        with self.assertRaises(runner.Refusal):
                            runner.run(m, target, transport, clock=Clock())
                        self.assertEqual(observed, [])
                        self.assertFalse(list((target / "receipts").glob("*.json")))
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
        for endpoint in ("https://example.org", "http://localhost:11434", "http://127.0.0.1:11434/x", "file:///tmp/x"):
            changed = copy.deepcopy(m)
            changed["endpoint"] = endpoint
            with self.assertRaises(runner.Refusal):
                runner.LoopbackTransport(changed)


if __name__ == "__main__":
    unittest.main()
