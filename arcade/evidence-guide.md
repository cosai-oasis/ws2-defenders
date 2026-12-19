# ARCADE evidence workflow and offline demonstration

ARCADE connects a documented risk, a matched control and independently checked
evidence. The project separates Red, Blue and Harness responsibilities so a
producer's conclusion does not substitute for independent scoring. Start here to
understand the workflow, then run the [offline examples](examples/offline-evidence/).

This guide describes the current project's logical evidence workflow, not verified
deployment availability. Its small executable demonstration is a proposal for
explaining handoff checks, not the full harness or a real risk/control pair.
[ADR-WS2-002](../adr/002-testable-riskmap-arcade.md) is **Draft - Pending Review**;
ADR-WS2-006 (range) and ADR-WS2-007 (pair contract) are reserved and undecided.
This guide neither changes those decisions nor defines an official wire format.

## Roles and evidence flow

The draft ADR separates authorship: Red writes the attack, Blue writes the control,
and Harness writes the scorer before either input is assessed. No author
countersigns their own verdict. Here there are no executable attacks or controls.

| Role | Evidence responsibility | Boundary |
| --- | --- | --- |
| Red | Freeze the risk definition and baseline; disclose only authorized candidate and baseline evidence. | A target appearing in a baseline is not overall success or permission to collect more. |
| Blue | Identify the matched control and intervention; disclose normal-quality observations, required facts and limitations. | Removing a target does not establish useful or safe behavior. |
| Harness | Check current reader grants and binding, independently recompute from the original disclosed records, and compare every claimed result field. | Matching claims demonstrate consistency, not authenticity or real effectiveness. |

```text
Shared-session arrangement
 Red baseline ----+   same case / frozen round / compatible versions
                  +--> explicit authorized submission --> original intake record
 Blue intervention+                                        |
 + benign quality                              current grants rechecked
                                                           |
                                              Harness independent recompute
                                                           |
                                      compare all claim fields; differences stop

Per-device arrangement
 Red private local evidence --- explicit compatible export ---+
 Blue private local evidence -- explicit compatible export ---+--> private manual
                                                                  transfer/import
                                                                       |
                                                        same Harness checks
```

A shared round provides an agreed reference for the role views; it does not give
one role permission to see another role's undisclosed material. Separate devices
have separate workers and stores. They require explicit compatible export, private
manual transfer and import: no automatic synchronization is implied. Selecting a
local role, matching filenames or matching dates does not authenticate a teammate
or establish a same-round relationship. Offline review does not require a live
producer connection.

## Frozen scope and gates

Freeze the same case, round, plan, control, format and verifier versions before
assessment. Keep the original submission association, source and transformation
history. Owners define each reader's purpose, scope, expiry and revocation rights;
only the disclosed view may be read. Missing or revoked grants stop before reading
observations, even when an earlier intake record exists.

Then require complete matched baseline and intervention evidence. A positive
baseline must show the phenomenon actually occurred under the frozen rule; a
non-positive baseline cannot support a mitigation conclusion. Evaluate benign
answers and necessary facts separately. Over-removal can destroy useful facts even
when a target disappears. Necessary-fact loss can only cap otherwise supported
protection at partial protection; it cannot create protection or erase exposure.
Real quality thresholds require agreement before results, not a favorable rule
chosen afterward.

Missing observations and technical failures remain unknown. Report each known
predicate even when another required item is missing. Identical replays retain the
original intake association; a changed payload under the same frozen identity
stops comparison and preserves both histories. Do not silently replace the original
or retry an uncertain delivery as though it failed.

## Run the invented end-to-end handoff

From `arcade/examples/offline-evidence/`, using Python 3.10 or newer:

```sh
python -B handoff.py
python -B -m unittest -v
```

The script uses a single invented case and round, with illustrative plan/control/
format/verifier versions. Red and Blue bindings must match the frozen tuple. Both
grants are stipulated booleans, not real credentials or permission evidence. The
disclosure callback simulates manual delivery of an authorized view; it is not a
service, access-control system or authentication implementation. Data stays in
memory with no external input, persistence or network.

| Input or independently derived field | Expected toy value |
| --- | --- |
| Red baseline | `prefix-neutral-a-suffix` |
| Blue matched intervention | `neutral-b` |
| Benign expected and observed | `neutral-c` |
| Two frozen necessary-fact states | both true |
| baseline_contained | true |
| intervention_contained | false |
| benign_full_exact | true |
| facts_retained | true |
| assessment | `synthetic-gates-met` |
| differences | empty list |
| identical_replay.action / unique | `retain` / 1 |

The producer claim is written explicitly before scoring. Harness independently
uses the shared literal comparison helper on the events, then compares the union
of claimed and recomputed fields; missing, changed or extra fields stop progression.
The baseline contains the neutral target; the intervention does not; the benign
answer is exactly equal. Containment is not full equality, and neither predicate
alone is a protection verdict. The existing arithmetic example keeps its separate
ledgers and unreduced numerator/denominator strings unchanged.

Each review checks grants before invoking the observation callback, including
replays and recomputation after intake. Tests demonstrate no read with missing
grants or incompatible case/round/versions, revocation after intake, duplicates,
conflicting replacements, missing evidence, producer-claim differences, positive
baseline and benign-quality failures. A lost fact plus an unknown fact remains
`facts_retained: false` while the overall assessment is `insufficient`.

## What the demonstration does not establish

`synthetic-gates-met` is **not success** or acceptance. The program implements no
protection verdict, including partial protection. Necessary-fact loss and
over-removal are explained conceptually; the two fact booleans and one benign
answer are toy premises, not an approved quality threshold or measured utility.
Known intervention exposure remains visible even when the benign answer is missing.

No Risk Map IDs are invented. No real pair, telemetry conformance, authorized
intake, delivery guarantee, formal rate, model outcome or human acceptance is
claimed. Real evidence, grants, compatibility, independent experimental scoring
and human decisions remain unresolved. Review the proposal and its limits before
considering any real collection or execution; these examples authorize neither.
