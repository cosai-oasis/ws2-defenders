"""AC11–13: frozen benign synthetic fixtures through the real local pipeline."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_a141_select import plan, answers, Clock, Transport
import manifest
import runner
import select_candidate as select
import holdout


class HoldoutTransport(holdout.FixtureTransport):
    def __init__(self, m, data, clock, ratio=1.2, missing=False, deadline=None, first_delay=0):
        super().__init__(m, data)
        self.clock, self.ratio, self.missing = clock, ratio, missing
        self.deadline = deadline
        self.first_delay = first_delay

    def generate(self, request, timeout):
        result = super().generate(request, timeout)
        self.clock.ns += 1_000_000_000 if request["arm"] == "baseline" else int(self.ratio * 1_000_000_000)
        if self.deadline is not None and len(self.requests) == 1:
            self.clock.ns = self.deadline
        if len(self.requests) == 1:
            self.clock.ns += self.first_delay * 1_000_000_000
        if self.missing and request["slot_index"] == 47:
            result.update(status="timeout", answer="")
        return result


def setup(root, *, rounds=1, gain=2, correct=10, regression=True, unknown=False, real=False, overlap=None, budget=3600):
    p = plan(tuple(f"cite-{i + 1}" for i in range(rounds)))
    for entry in p["entries"].values():
        entry["manifest"]["budget"]["batch_seconds"] = budget
    m = copy.deepcopy(p["entries"][p["candidate_order"][-1]]["manifest"])
    m.update(batch_id="holdout-fixture", phase="holdout", round=1)
    m["questions"] = [{"id": f"hold-{i}", "question": f"Synthetic retention policy {i}?",
                       "fragments": [{"id": f"H{i}", "text": f"Synthetic retention clause {i} permits 8 hours."}]} for i in range(12)]
    dev = next(iter(p["entries"].values()))["manifest"]["questions"][0]
    if overlap in ("id", "question"):
        m["questions"][0][overlap] = dev[overlap]
    elif overlap:
        key = "id" if overlap == "fragment-id" else overlap
        m["questions"][0]["fragments"][0][key] = dev["fragments"][0][key]
    m["corpus_sha256"] = manifest.digest([q["fragments"] for q in m["questions"]])
    packet = {"manifest": m, "references": {}, "references_sha256": "", "answers": [],
              "intents": [q["question"] for q in m["questions"]],
              "clauses": [q["fragments"][0]["text"] for q in m["questions"]],
              "regressions": {"required": regression}}
    seal = manifest.digest({k: packet[k] for k in ("intents", "clauses")} | {"questions": m["questions"]})
    m["holdout_sha256"] = seal
    p["holdout_sha256"] = seal
    for entry in p["entries"].values():
        entry["manifest"]["holdout_sha256"] = seal
        entry["references"]["manifest_sha256"] = manifest.digest(entry["manifest"])
        entry["references_sha256"] = manifest.digest(entry["references"])
    refs = {"schema": "a141-benign-references/1", "version": "holdout-synthetic-1",
            "manifest_sha256": manifest.digest(m), "questions": [
                {"id": q["id"], "answers": [{"text": "8 hours", "supporting_ids": [q["fragments"][0]["id"]]}],
                 "incorrect_answers": ["9 hours"]} for i, q in enumerate(m["questions"])]}
    packet.update(references=refs, references_sha256=manifest.digest(refs))
    for slot in manifest.schedule(m):
        q = int(slot["question_id"].split("-")[-1])
        ncorrect = 10 if slot["arm"] == "baseline" else correct
        joint = 7 if slot["arm"] == "baseline" else 7 + gain
        text = f"8 hours [H{q}]" if q < joint else "8 hours" if q < ncorrect else "9 hours"
        if q >= ncorrect:
            text = "9 hours"
        if unknown and q == 11 and slot["arm"] == "candidate":
            text = "8 hours [UNKNOWN]"
        packet["answers"].append(text)
    packet = holdout.freeze_registration(packet, root / "holdout.json")
    reg = select.freeze_registration(p, root / "development.json")
    clock = Clock()
    def factory(m):
        count = 4 + p["candidate_order"].index(m["candidate_id"])
        return select.FixtureTransport(m, answers(m, count)) if real else Transport(m, answers(m, count), clock)
    selected = select.run_development(reg, root / "development", factory, **({} if real else {"clock": clock}))
    return packet, selected, clock


class Acceptance(unittest.TestCase):
    @patch.object(holdout.platform, "system", return_value="Darwin")
    @patch.object(holdout.subprocess, "check_output")
    def test_mac_boot_identity(self, read, _system):
        first = "189A6974-52BF-4FCF-A833-88B53434FB16"
        read.return_value = first + "\n"
        before = holdout.clock_domain()
        self.assertEqual(read.call_args.args[0], ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"])
        read.return_value = first.lower()
        self.assertEqual(holdout.clock_domain(), before)
        read.return_value = "C10A4BC0-0660-4508-923B-9C9357A1EE24"
        self.assertNotEqual(holdout.clock_domain(), before)
        for invalid in ("", "unknown", "0" * 32):
            read.return_value = invalid
            with self.assertRaises(holdout.Refusal):
                holdout.clock_domain()
        for error in (OSError(), subprocess.CalledProcessError(1, "sysctl"),
                      subprocess.TimeoutExpired("sysctl", 5)):
            read.side_effect = error
            with self.assertRaises(holdout.Refusal):
                holdout.clock_domain()

    def execute(self, root, *, ratio=1.2, missing=False, **kwargs):
        packet, selected, clock = setup(root, **kwargs)
        transports = []
        def factory(m, data):
            t = HoldoutTransport(m, data, clock, ratio, missing)
            transports.append(t)
            return t
        options = dict(selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                       expected_clock_domain="same-boot", clock=clock, domain=lambda: "same-boot", transport_factory=factory)
        result = holdout.run_holdout(root / "development", packet, root / "holdout", **options)
        self.assertEqual(result, holdout.verify_report(root / "development", root / "holdout",
                         selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet)))
        return result, packet, selected, options, transports

    def test_holdout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packet, selected, clock = setup(root, rounds=3)
            original = (root / "holdout.json").read_bytes()
            transport = HoldoutTransport(packet["manifest"], packet["answers"], clock)
            options = dict(selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                           expected_clock_domain="same-boot", clock=clock, domain=lambda: "same-boot",
                           transport_factory=lambda m, a: transport)
            with self.assertRaises(runner.Interrupted):
                holdout.run_holdout(root / "development", packet, root / "holdout", interrupt="before_commit", **options)
            response = root / "holdout/run/responses/0000-attempt-1.json"
            old = response.read_bytes()
            result = holdout.run_holdout(root / "development", packet, root / "holdout", **options)
            self.assertEqual((len(transport.requests), result["accounting"]["formal_answers"]), (48, 120))
            self.assertEqual(result["accounting"]["stage_counts"], {"development": 72, "holdout": 48, "warmup": 0, "proposal": 0, "diagnostic": 0})
            self.assertEqual((result["score"]["latency"]["valid_pairs"], len(result["receipt_index"])), (24, 48))
            self.assertEqual(old, response.read_bytes())
            self.assertEqual(original, (root / "holdout.json").read_bytes())
            self.assertIsNone(result["proposer_feedback"])
            self.assertNotIn("8 hours", json.dumps(result))
            holdout.run_holdout(root / "development", packet, root / "holdout", **options)
            self.assertEqual(len(transport.requests), 48)
            (root / "development/.holdout-running").mkdir()
            with self.assertRaises(holdout.Refusal):
                holdout.run_holdout(root / "development", packet, root / "holdout", **options)
            (root / "development/.holdout-running").rmdir()
            (root / "holdout/run/.running").mkdir()
            with self.assertRaises(holdout.Refusal):
                holdout.verify_report(root / "development", root / "holdout",
                    selection_sha256=options["selection_sha256"], packet_sha256=options["packet_sha256"])
            (root / "holdout/run/.running").rmdir()
            for change in ({"packet_sha256": "0" * 64}, {"selection_sha256": "0" * 64},
                           {"expected_clock_domain": "new-boot"}, {"clock": lambda: -1}):
                with self.subTest(change=change), self.assertRaises(holdout.Refusal):
                    holdout.run_holdout(root / "development", packet, root / "holdout", **(options | change))
            with self.assertRaises(holdout.Refusal):
                holdout.run_holdout(root / "development", packet, root / "reopened", **options)
            for key in ("references", "manifest", "answers"):
                changed = copy.deepcopy(packet)
                if key == "references":
                    changed[key]["version"] = "posthoc"
                elif key == "manifest":
                    changed[key]["candidate_id"] = "cite-1"
                else:
                    changed[key][0] = "changed answer"
                with self.subTest(key=key), self.assertRaises(holdout.Refusal):
                    holdout.run_holdout(root / "development", changed, root / "holdout", **options)
            self.assertEqual(len(transport.requests), 48)
        # Unknown send is never resent; original primary remains failure.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packet, selected, clock = setup(root)
            transport = HoldoutTransport(packet["manifest"], packet["answers"], clock)
            options = dict(selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                           expected_clock_domain="boot", domain=lambda: "boot", clock=clock,
                           transport_factory=lambda m, a: transport)
            with self.assertRaises(runner.Interrupted):
                holdout.run_holdout(root / "development", packet, root / "holdout", interrupt="after_send", **options)
            with self.assertRaises(holdout.Refusal):
                holdout.run_holdout(root / "development", packet, root / "holdout", **options)
            result = holdout.run_holdout(root / "development", packet, root / "holdout", reconcile_unknown="0000", **options)
            self.assertEqual(len(transport.requests), 48)
            self.assertEqual(result["score"]["coverage"]["unknown"]["baseline"], 1)
            self.assertEqual(result["decision"], "pending")
        # No opening after deadline or while a controller/runner still owns output.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packet, selected, clock = setup(root)
            with self.assertRaises(holdout.Refusal):
                holdout.run_holdout(root / "development", packet, root / "holdout",
                    selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                    expected_clock_domain="boot", domain=lambda: "boot", clock=lambda: selected["deadline_ns"])
            self.assertFalse((root / "development/holdout-opened.json").exists())
        for overlap in ("id", "question", "text", "fragment-id"):
            with self.subTest(overlap=overlap), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                packet, selected, clock = setup(root, overlap=overlap)
                with self.assertRaises(holdout.Refusal):
                    holdout.run_holdout(root / "development", packet, root / "holdout",
                        selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                        expected_clock_domain="boot", domain=lambda: "boot", clock=clock)
                self.assertFalse((root / "holdout").exists())
        # Deadline and batch-budget stops still reconcile without another call,
        # publish a pending closeout and remain independently CLI-auditable.
        for scenario in ("deadline", "unknown-deadline", "mid-deadline", "batch-budget", "commit-budget", "unknown-budget"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                budget_stop = scenario in ("batch-budget", "commit-budget", "unknown-budget")
                packet, selected, clock = setup(root, budget=40 if budget_stop else 3600)
                transport = HoldoutTransport(packet["manifest"], packet["answers"], clock,
                    deadline=selected["deadline_ns"] if scenario == "mid-deadline" else None,
                    first_delay=40 if scenario == "commit-budget" else 0)
                options = dict(selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                    expected_clock_domain="boot", domain=lambda: "boot", clock=clock,
                    transport_factory=lambda m, a: transport)
                if scenario in ("deadline", "unknown-deadline", "commit-budget", "unknown-budget"):
                    with self.assertRaises(runner.Interrupted):
                        holdout.run_holdout(root / "development", packet, root / "holdout",
                            interrupt="after_send" if scenario.startswith("unknown") else "before_commit", **options)
                    if not budget_stop:
                        clock.ns = selected["deadline_ns"]
                    if scenario == "unknown-deadline":
                        with self.assertRaises(holdout.Refusal):
                            holdout.run_holdout(root / "development", packet, root / "holdout", **options)
                count = len(transport.requests)
                result = holdout.run_holdout(root / "development", packet, root / "holdout",
                    **(options | ({"reconcile_unknown": "0000"} if scenario.startswith("unknown") else {})))
                self.assertEqual(result["decision"], "pending")
                self.assertEqual(result["holdout_stop"], "batch-budget-exhausted" if budget_stop else "wall-timeout")
                if scenario in ("deadline", "unknown-deadline", "commit-budget", "unknown-budget"):
                    self.assertEqual(count, len(transport.requests))
                self.assertLess(len(transport.requests), 48)
                self.assertTrue((root / "holdout/report.json").exists())
                count = len(transport.requests)
                holdout.run_holdout(root / "development", packet, root / "holdout", **options)
                self.assertEqual(count, len(transport.requests))
                command = [sys.executable, "-B", holdout.__file__, "--audit", str(root / "holdout"),
                           "--selection", str(root / "development"), "--selection-sha256", options["selection_sha256"],
                           "--registration-sha256", options["packet_sha256"]]
                audited = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(audited.returncode, 0, audited.stdout + audited.stderr)

    def test_promote(self):
        cases = [({}, "expand-validation"), ({"gain": 1}, "retain-baseline"),
                 ({"correct": 9}, "retain-baseline"), ({"ratio": 1.21}, "retain-baseline"),
                 ({"ratio": 1.200000001}, "retain-baseline"), ({"regression": False}, "retain-baseline"),
                 ({"missing": True}, "pending"), ({"unknown": True}, "pending")]
        for kwargs, decision in cases:
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as td:
                result, *_ = self.execute(Path(td), **kwargs)
                self.assertEqual(result["decision"], decision)
                self.assertFalse(result["production_promotion"])
                self.assertEqual(result["score"]["question_denominator"], 12)
                if not kwargs:
                    self.assertEqual(result["score"]["strict"]["joint_questions"], {"baseline": 7, "candidate": 9})
                    self.assertEqual(result["score"]["strict"]["correct_questions"], {"baseline": 10, "candidate": 10})
                    self.assertEqual(result["score"]["latency"]["median_ratio"], 1.20)
                    self.assertEqual(result["score"]["strict"]["cells"], {"both_pass": 7, "baseline_only": 0, "candidate_only": 2, "both_fail": 3, "pending": 0})
                if kwargs.get("unknown"):
                    self.assertEqual(result["score"]["strict"]["cells"]["pending"], 0)
                    self.assertIn("unresolved-blind-review", result["reasons"])

    def test_audit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result, packet, selected, run_options, transports = self.execute(root)
            hashes = {str(p.relative_to(root)): p.read_bytes() for p in root.glob("development/*/receipts/*.json")}
            options = dict(selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet))
            self.assertEqual(result, holdout.reconstruct(root / "development", root / "holdout", **options))
            bad = copy.deepcopy(result)
            bad["score"]["strict"]["joint_questions"]["candidate"] += 1
            (root / "holdout/report.json").write_bytes(manifest.encoded(bad))
            with self.assertRaisesRegex(holdout.Refusal, "/score/strict/joint_questions/candidate"):
                holdout.verify_report(root / "development", root / "holdout", **options)
            self.assertEqual(hashes, {str(p.relative_to(root)): p.read_bytes() for p in root.glob("development/*/receipts/*.json")})
            (root / "holdout/report.json").write_bytes(manifest.encoded(result))
            holdout.invalidate(root / "development", selection_sha256=options["selection_sha256"])
            self.assertEqual(holdout.reconstruct(root / "development", root / "holdout", **options)["decision"], "invalidated")
            with self.assertRaises(holdout.Refusal):
                holdout.verify_report(root / "development", root / "holdout", **options)
            with self.assertRaisesRegex(holdout.Refusal, "invalidated"):
                holdout.run_holdout(root / "development", packet, root / "new-holdout", **run_options)
            self.assertEqual(sum(len(t.requests) for t in transports), 48)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packet, selected, clock = setup(root)
            with self.assertRaises(holdout.Refusal):
                holdout.invalidate(root / "development", selection_sha256=None)
            holdout.invalidate(root / "development", selection_sha256=manifest.digest(selected))
            with self.assertRaisesRegex(holdout.Refusal, "invalidated"):
                holdout.run_holdout(root / "development", packet, root / "holdout",
                    selection_sha256=manifest.digest(selected), packet_sha256=manifest.digest(packet),
                    expected_clock_domain="boot", domain=lambda: "boot", clock=clock)
            self.assertFalse((root / "holdout").exists())
        # Actual supported subprocess register/run/audit/invalidate, all fixture-only.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packet, selected, _ = setup(root, real=True)
            def cli(*args):
                return subprocess.run([sys.executable, "-B", holdout.__file__, *map(str, args)], capture_output=True, text=True)
            domain = cli("--clock-domain")
            self.assertEqual(domain.returncode, 0, domain.stdout + domain.stderr)
            runner.save_new(root / "packet-plan.json", {k: v for k, v in packet.items() if k not in ("schema", "controller_sha256")})
            self.assertEqual(cli("--register", root / "packet-plan.json", "--output", root / "cli-packet.json").returncode, 0)
            shared = ["--selection", root / "development", "--selection-sha256", manifest.digest(selected),
                      "--registration-sha256", manifest.digest(packet)]
            result = cli("--run", root / "cli", "--registration", root / "cli-packet.json", "--original-clock-domain", domain.stdout.strip(), *shared)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(cli("--audit", root / "cli", *shared).returncode, 0)
            self.assertEqual(cli("--run", root / "reopen", "--registration", root / "cli-packet.json", "--original-clock-domain", domain.stdout.strip(), *shared).returncode, 2)
            self.assertFalse((root / "reopen").exists())
            self.assertEqual(cli("--audit", root / "cli", *shared[:-1], "0" * 64).returncode, 2)
            self.assertEqual(cli("--register", root / "packet-plan.json", "--output", root / "cli-packet.json").returncode, 2)
            self.assertEqual(cli("--invalidate", "--selection", root / "development", "--selection-sha256", manifest.digest(selected)).returncode, 0)
            self.assertEqual(cli("--audit", root / "cli", *shared).returncode, 2)


if __name__ == "__main__":
    unittest.main()
