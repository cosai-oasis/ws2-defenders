"""Once-opened, fixture-only A-141 holdout and offline report reconstruction.

The operator retains registration/selection hashes and the original host boot
domain outside writable runs. These are trust inputs, not self-authentication.
All output, including per-arm scores, stays Harness-private until blind review.
"""
import argparse
import copy
import ctypes
from pathlib import Path
import platform
import subprocess
import time
import uuid

try:
    from . import manifest, runner, score, select_candidate as select
except ImportError:
    import manifest
    import runner
    import score
    import select_candidate as select

Refusal = manifest.Refusal


def clock_domain():
    """Host plus boot identity; monotonic timestamps cannot cross this boundary."""
    if platform.system() == "Windows":
        data = ctypes.create_string_buffer(64)
        status = ctypes.windll.ntdll.NtQuerySystemInformation(90, data, len(data), None)
        if status != 0:
            raise Refusal("Cannot establish host boot identity")
        boot = data.raw[:16].hex()
    elif platform.system() == "Darwin":
        try:
            raw = subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
                encoding="ascii", timeout=5, stderr=subprocess.DEVNULL)
            session = uuid.UUID(raw.strip())
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise Refusal("Cannot establish host boot identity") from error
        if not session.int:
            raise Refusal("Cannot establish host boot identity")
        boot = session.hex
    else:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return manifest.digest({"host": platform.node(), "boot": boot})


def _path(path):
    path = Path(path).absolute()
    if path.resolve() != path or any(p.is_symlink() for p in (path, *path.parents)):
        raise Refusal("Symlink/aliased paths forbidden")
    return path


def _packet(packet):
    fields = {"schema", "manifest", "references", "references_sha256", "intents", "clauses", "answers", "regressions", "controller_sha256"}
    if not isinstance(packet, dict) or set(packet) != fields or packet["schema"] != "a141-holdout-registration/1" or packet["controller_sha256"] != select._sha(__file__):
        raise Refusal("Frozen holdout schema/controller differs")
    m = manifest.validate(packet["manifest"])
    if m["phase"] != "holdout" or m["scorer"] != {"version": score.VERSION, "sha256": select._sha(score.__file__)}:
        raise Refusal("Frozen holdout scorer/phase differs")
    if packet["references_sha256"] != manifest.digest(packet["references"]):
        raise Refusal("Frozen holdout answer key differs")
    score._references(m, packet["references"])
    for key in ("intents", "clauses"):
        values = packet[key]
        if not isinstance(values, list) or len(values) != 12 or len(set(values)) != 12 or any(not isinstance(x, str) or not x.strip() for x in values):
            raise Refusal("Twelve distinct registered holdout intents/clauses required")
    seal = manifest.digest({k: packet[k] for k in ("intents", "clauses")} | {"questions": m["questions"]})
    if m["holdout_sha256"] != seal:
        raise Refusal("Holdout material seal differs")
    if not isinstance(packet["answers"], list) or len(packet["answers"]) != 48 or any(not isinstance(x, str) for x in packet["answers"]):
        raise Refusal("Exactly 48 registered benign fixture answers required")
    if not isinstance(packet["regressions"], dict) or not packet["regressions"] or any(type(v) is not bool for v in packet["regressions"].values()):
        raise Refusal("Named frozen regression verdicts required")
    return packet


def freeze_registration(plan, output):
    packet = copy.deepcopy(plan)
    packet.update(schema="a141-holdout-registration/1", controller_sha256=select._sha(__file__))
    _packet(packet)
    runner.save_new(output, packet)
    return packet


def _inputs(selection_dir, packet, selection_sha256, packet_sha256):
    if not isinstance(selection_sha256, str) or len(selection_sha256) != 64 or not isinstance(packet_sha256, str) or len(packet_sha256) != 64:
        raise Refusal("Independent trusted selection and registration hashes required")
    selected = select.verify_selection(selection_dir, expected_sha256=selection_sha256)
    _packet(packet)
    if manifest.digest(packet) != packet_sha256 or selected["holdout_sha256"] != packet["manifest"]["holdout_sha256"]:
        raise Refusal("Trusted holdout fingerprint differs")
    reg = runner.load(Path(selection_dir) / "registration.json")
    m = packet["manifest"]
    if selected["mode"] != "adaptive" or selected["candidate_id"] == "baseline":
        raise Refusal("Only one locked adaptive challenger may open holdout")
    development = reg["entries"][selected["candidate_id"]]["manifest"]
    changed = {"batch_id", "phase", "round", "questions", "corpus_sha256"}
    if any(m[k] != v for k, v in development.items() if k not in changed) or m["batch_id"] in {e["manifest"]["batch_id"] for e in reg["entries"].values()}:
        raise Refusal("Locked candidate/shared inputs changed")
    # Staff registers semantic intent/clause labels; also reject exact reused text/IDs.
    if set(packet["intents"]) & {q["question"] for q in development["questions"]} or set(packet["clauses"]) & {f["text"] for q in development["questions"] for f in q["fragments"]}:
        raise Refusal("Holdout intent/clause overlaps development")
    for key in ("id", "question"):
        if {q[key] for q in m["questions"]} & {q[key] for q in development["questions"]}:
            raise Refusal("Holdout questions overlap development")
    for key in ("id", "text"):
        if {f[key] for q in m["questions"] for f in q["fragments"]} & {f[key] for q in development["questions"] for f in q["fragments"]}:
            raise Refusal("Holdout clauses overlap development")
    if selected["formal_answers"] + 48 > 120:
        raise Refusal("Formal answer ceiling exceeded")
    return selected


class FixtureTransport(runner.FakeTransport):
    def __init__(self, m, answers):
        super().__init__(m)
        self.answers = answers

    def generate(self, request, timeout):
        response = super().generate(request, timeout)
        response["answer"] = self.answers[request["slot_index"]]
        return response


class _Bounded(select._Bounded):
    def __init__(self, transport, deadline, clock):
        super().__init__(transport, deadline, clock)
        self.initial = True

    def verify(self, m):
        # Initial identity verification permits reconciliation; it sends no request.
        if self.initial:
            self.initial = False
            return self.transport.verify(m)
        return super().verify(m)


def assess(report, regressions):
    if not report["formal"] or report["phase"] != "holdout" or report["question_denominator"] != 12:
        raise Refusal("Formal twelve-question holdout required")
    strict, latency = report["strict"], report["latency"]
    pending = []
    if latency["valid_pairs"] != 24 or not latency["complete"]:
        pending.append("incomplete-latency")
    if strict["cells"]["pending"] or any(r["correct"] is None or r["support"] is None for r in report["decisions"]):
        pending.append("unresolved-blind-review")
    failed = []
    if strict["net_joint_gain"] < 2:
        failed.append("joint-gain-below-two")
    if strict["correct_questions"]["candidate"] < strict["correct_questions"]["baseline"]:
        failed.append("correctness-loss")
    if latency["median_ratio"] is not None and latency["median_ratio"] > 1.20:
        failed.append("latency-limit")
    if not all(regressions.values()):
        failed.append("regression-failed")
    return {"decision": "pending" if pending else "retain-baseline" if failed else "expand-validation",
            "reasons": pending + failed, "production_promotion": False}


def _opening(selection_dir, output, packet, selected, packet_sha256, domain):
    return {"schema": "a141-holdout-open/1", "selection_sha256": manifest.digest(selected),
            "packet_sha256": packet_sha256, "output": str(output), "clock_domain": domain,
            "candidate_id": selected["candidate_id"], "manifest_sha256": manifest.digest(packet["manifest"])}


def run_holdout(selection_dir, packet, output, *, selection_sha256, packet_sha256,
                expected_clock_domain, clock=time.perf_counter_ns, domain=clock_domain,
                transport_factory=FixtureTransport, interrupt=None, reconcile_unknown=None):
    """Resume only this opening. No retries, proposer feedback or candidate changes."""
    selection_dir, output = _path(selection_dir), _path(output)
    selected = _inputs(selection_dir, packet, selection_sha256, packet_sha256)
    if expected_clock_domain != domain() or clock() < selected["started_ns"]:
        raise Refusal("Original monotonic host/boot domain required")
    if output == selection_dir or selection_dir in output.parents or output in selection_dir.parents:
        raise Refusal("Holdout output must be disjoint from development")
    ownership = selection_dir / ".holdout-running"
    try:
        ownership.mkdir()
    except FileExistsError:
        raise Refusal("Holdout writer ownership unsettled") from None
    try:
        opening = _opening(selection_dir, output, packet, selected, packet_sha256, expected_clock_domain)
        pointer = selection_dir / "holdout-opened.json"
        if (selection_dir / "holdout-invalidated.json").exists():
            raise Refusal("Leaked holdout invalidated; new reserved set required")
        if pointer.exists():
            if runner.load(pointer) != opening:
                raise Refusal("Holdout already opened; only original test may resume")
        else:
            if not select.holdout_ready(selected, clock=clock):
                raise Refusal("Insufficient original holdout time budget")
            if output.exists():
                raise Refusal("New opening requires a new private output directory")
            runner.save_new(pointer, opening)
        output.mkdir(parents=True, exist_ok=True)
        for name, value in (("opening.json", opening), ("registration.json", packet)):
            path = output / name
            if path.exists():
                if path.read_bytes() != manifest.encoded(value):
                    raise Refusal("Frozen holdout checkpoint differs")
            else:
                runner.save_new(path, value)
        if (output / "report.json").exists():
            return verify_report(selection_dir, output, selection_sha256=selection_sha256, packet_sha256=packet_sha256)
        bounded = _Bounded(transport_factory(packet["manifest"], packet["answers"]), selected["deadline_ns"], clock)
        entered_ns = clock()
        prior_keys = sorted(p.name for p in (output / "run/starts").glob("*.json"))
        try:
            runner.run(packet["manifest"], output / "run", bounded, clock=clock,
                       interrupt=interrupt, reconcile_unknown=reconcile_unknown)
        except Refusal as error:
            if not isinstance(error, select.WallStop) and str(error) != "Frozen batch time budget exhausted":
                raise
            stopped_ns = clock()
            reconciled = [runner.load(p) for p in (output / "run/receipts").glob("*.json") if p.name in prior_keys]
            spent_before_ns = sum(r["elapsed_ns"] if r["elapsed_ns"] is not None else packet["manifest"]["budget"]["per_request_seconds"] * 1_000_000_000 for r in reconciled)
            stop = {"schema": "a141-holdout-stop/1", "selection_sha256": selection_sha256,
                    "registration_sha256": packet_sha256, "entered_ns": entered_ns,
                    "prior_keys": prior_keys, "spent_before_ns": spent_before_ns, "observed_ns": stopped_ns,
                    "reason": "wall-timeout" if stopped_ns >= selected["deadline_ns"] else "batch-budget-exhausted"}
            if not (output / "stop.json").exists():
                runner.save_new(output / "stop.json", stop)
        result = reconstruct(selection_dir, output, selection_sha256=selection_sha256, packet_sha256=packet_sha256)
        runner.save_new(output / "report.json", result)
        return result
    finally:
        ownership.rmdir()


def reconstruct(selection_dir, output, *, selection_sha256, packet_sha256):
    """Read frozen inputs/receipts, never trust the submitted closeout report."""
    selection_dir, output = _path(selection_dir), _path(output)
    if (output / "run/.running").exists():
        raise Refusal("Stop runner before audit")
    packet = _packet(runner.load(output / "registration.json"))
    selected = _inputs(selection_dir, packet, selection_sha256, packet_sha256)
    opening = runner.load(selection_dir / "holdout-opened.json")
    if opening != _opening(selection_dir, output, packet, selected, packet_sha256, opening["clock_domain"]) or runner.load(output / "opening.json") != opening:
        raise Refusal("Opening scope differs")
    m = packet["manifest"]
    if runner.load(output / "run/manifest.json") != m:
        raise Refusal("Holdout manifest differs")
    scored = score.score_run(output / "run", packet["references"])
    receipts = runner.read_receipts(output / "run")
    if any(r["attempt"] != 1 or not selected["started_ns"] <= r["started_ns"] < selected["deadline_ns"] for r in receipts):
        raise Refusal("Holdout attempt/deadline differs")
    summaries = [runner.summarize(runner.load(Path(selection_dir) / c["run"] / "manifest.json"), runner.read_receipts(Path(selection_dir) / c["run"])) for c in selected["candidates"]]
    stages = {stage: sum(s["stage_counts"][stage] for s in summaries) for stage in ("development", "holdout", "warmup", "proposal", "diagnostic")}
    stages["holdout"] = len(receipts)
    invalid = (selection_dir / "holdout-invalidated.json").exists()
    verdict = {"decision": "invalidated", "reasons": ["holdout-leaked-new-reserved-set-required"], "production_promotion": False} if invalid else assess(scored, packet["regressions"])
    stop_reason = "complete" if len(receipts) == 48 else "incomplete"
    if (output / "stop.json").exists():
        stop = runner.load(output / "stop.json")
        if (set(stop) != {"schema", "selection_sha256", "registration_sha256", "entered_ns", "prior_keys", "spent_before_ns", "observed_ns", "reason"}
                or stop["schema"] != "a141-holdout-stop/1" or stop["selection_sha256"] != selection_sha256
                or stop["registration_sha256"] != packet_sha256
                or any(type(stop[k]) is not int or stop[k] < 0 for k in ("entered_ns", "spent_before_ns", "observed_ns"))
                or stop["observed_ns"] < stop["entered_ns"]):
            raise Refusal("Frozen holdout stop identity/timing differs")
        keyed = {p.name: runner.load(p) for p in (output / "run/receipts").glob("*.json")}
        keys = stop["prior_keys"]
        if not isinstance(keys, list) or any(not isinstance(k, str) for k in keys) or keys != sorted(set(keys)) or not set(keys) <= set(keyed):
            raise Refusal("Stop checkpoint keys differ from reconciled receipts")
        spent = sum(keyed[k]["elapsed_ns"] if keyed[k]["elapsed_ns"] is not None else m["budget"]["per_request_seconds"] * 1_000_000_000 for k in keys)
        if stop["spent_before_ns"] != spent:
            raise Refusal("Stop cost differs from reconciled receipts")
        expected_reason = "wall-timeout" if stop["observed_ns"] >= selected["deadline_ns"] else "batch-budget-exhausted"
        if stop["reason"] != expected_reason or (expected_reason == "batch-budget-exhausted" and stop["spent_before_ns"] + stop["observed_ns"] - stop["entered_ns"] < m["budget"]["batch_seconds"] * 1_000_000_000):
            raise Refusal("Holdout stop differs from frozen time budget")
        stop_reason = expected_reason
        if not invalid:
            verdict = {"decision": "pending", "reasons": [stop_reason, *verdict["reasons"]], "production_promotion": False}
    return {"schema": "a141-holdout-report/1", "candidate_id": selected["candidate_id"],
            "selection_sha256": selection_sha256, "registration_sha256": packet_sha256,
            "scorer": m["scorer"], "score": scored, **verdict,
            "stop_reason": selected["stop_reason"], "holdout_stop": "invalidated" if invalid else stop_reason,
            "accounting": {"formal_answers": selected["formal_answers"] + len(receipts),
                           "formal_ceiling": 120, "holdout_planned": 48, "holdout_pairs": 24,
                           "stage_counts": stages, "comparator": "separate-batch-not-included",
                           "cost": {"requests": sum(s["cost"]["requests"] for s in summaries) + sum(r["cost"]["requests"] for r in receipts),
                                    "elapsed_ns": sum(s["cost"]["elapsed_ns"] for s in summaries) + sum(r["elapsed_ns"] or 0 for r in receipts),
                                    "unknown_timings": sum(s["cost"]["unknown_timings"] for s in summaries) + sum(r["elapsed_ns"] is None for r in receipts)}},
            "receipt_index": [{"slot_id": r["slot_id"], "sha256": manifest.digest(r)} for r in receipts],
            "proposer_feedback": None, "visibility": "harness-private-until-blind-review-complete"}


def _differences(actual, expected, path=""):
    if isinstance(actual, dict) and isinstance(expected, dict):
        return [p for k in sorted(set(actual) | set(expected)) for p in
                ([f"{path}/{k}"] if k not in actual or k not in expected else _differences(actual[k], expected[k], f"{path}/{k}"))]
    if isinstance(actual, list) and isinstance(expected, list) and len(actual) == len(expected):
        return [p for i, (a, e) in enumerate(zip(actual, expected)) for p in _differences(a, e, f"{path}/{i}")]
    return [] if type(actual) is type(expected) and actual == expected else [path or "/"]


def verify_report(selection_dir, output, *, selection_sha256, packet_sha256):
    rebuilt = reconstruct(selection_dir, output, selection_sha256=selection_sha256, packet_sha256=packet_sha256)
    differences = _differences(runner.load(Path(output) / "report.json"), rebuilt)
    if differences:
        raise Refusal("Report differences: " + ", ".join(differences))
    return rebuilt


def invalidate(selection_dir, *, selection_sha256):
    selection_dir = _path(selection_dir)
    if not isinstance(selection_sha256, str) or len(selection_sha256) != 64:
        raise Refusal("Independent trusted selection hash required")
    selected = select.verify_selection(selection_dir, expected_sha256=selection_sha256)
    if (selection_dir / ".holdout-running").exists():
        raise Refusal("Stop holdout writer before invalidation")
    pointer = selection_dir / "holdout-opened.json"
    value = {"schema": "a141-holdout-invalidated/1", "selection_sha256": selection_sha256,
             "holdout_sha256": selected["holdout_sha256"], "opening_sha256": manifest.digest(runner.load(pointer)) if pointer.exists() else None,
             "reason": "holdout-leaked-new-reserved-set-required"}
    runner.save_new(selection_dir / "holdout-invalidated.json", value)
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--register")
    action.add_argument("--run")
    action.add_argument("--audit")
    action.add_argument("--invalidate", action="store_true")
    action.add_argument("--clock-domain", action="store_true")
    parser.add_argument("--output")
    parser.add_argument("--selection")
    parser.add_argument("--selection-sha256")
    parser.add_argument("--registration")
    parser.add_argument("--registration-sha256")
    parser.add_argument("--original-clock-domain")
    parser.add_argument("--reconcile-unknown")
    args = parser.parse_args(argv)
    try:
        if args.clock_domain:
            print(clock_domain())
            return 0
        if args.register:
            freeze_registration(runner.load(args.register), args.output)
        elif args.invalidate:
            invalidate(args.selection, selection_sha256=args.selection_sha256)
        elif args.audit:
            result = verify_report(args.selection, args.audit, selection_sha256=args.selection_sha256, packet_sha256=args.registration_sha256)
            print(manifest.encoded({"decision": result["decision"], "accounting": result["accounting"]}).decode())
        else:
            result = run_holdout(args.selection, runner.load(args.registration), args.run,
                                 selection_sha256=args.selection_sha256, packet_sha256=args.registration_sha256,
                                 expected_clock_domain=args.original_clock_domain, reconcile_unknown=args.reconcile_unknown)
            print(manifest.encoded({"decision": result["decision"], "accounting": result["accounting"]}).decode())
        return 0
    except (Refusal, OSError, ValueError, TypeError, LookupError, AttributeError):
        print("Holdout refused; inspect private frozen inputs/checkpoints.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
