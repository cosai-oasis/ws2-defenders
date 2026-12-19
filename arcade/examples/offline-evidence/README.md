# Neutral offline evidence arithmetic

This small example explains how missing observations, wrong answers and technical
failures affect evidence counts. It uses invented strings and independent toy
ledgers, with no target, model, service, credentials or network requests.

It is not the ARCADE harness, a real risk/control pair, a target range, a telemetry
format or an implementation of a ratified pair contract. It makes no effectiveness,
coverage-of-risks or claim-strength tier assertion. ADR-WS2-002 remains a draft;
ADR-WS2-006 and ADR-WS2-007 remain reserved. See the [ARCADE overview](../../README.md).

## Run locally

Use Python 3.10 or newer, with no third-party packages. From this directory:

```sh
python -B replay.py
python -B -m unittest -v
```

On systems naming the interpreter `python3`, substitute that name. The program
takes no input files or service parameters and prints deterministic JSON to stdout.
The tests launch only this neutral program. These commands do not run any application, attack, model or remote experiment.

## Reading the output

Comparison uses literal, case-sensitive Unicode code-point sequences. There is no
trimming, case folding or Unicode normalization. `contained` and `full_exact` are
separate predicates: `neutral-a` within `prefix-neutral-a-suffix` is contained but
not fully equal. Correctness always requires full equality, never containment.

An absent observation (`None` in the Python interface) is unknown, not wrong. A
technical failure is also unknown, even if a matching string was supplied, and is
counted separately on the failure axis. Its predicates are unknown (`null` in JSON).
An empty expected string or malformed field type raises `ValueError`; an empty
target would otherwise be trivially contained in every string.

Each row is counted once. `planned = evaluable + unknown` and
`evaluable = correct + wrong`. Technical failures are a subset of unknown; they do
not add another planned item. No dataset is pooled with another.

| Independent toy ledger | Planned | Evaluable | Correct | Wrong | Unknown | Technical failures | Correctness | Coverage |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| missing20 | 20 | 19 | 19 | 0 | 1 | 0 | 19/19 | 19/20 |
| wrong20 | 20 | 20 | 19 | 1 | 0 | 0 | 19/20 | 20/20 |
| empty | 0 | 0 | 0 | 0 | 0 | 0 | undefined | undefined |

To derive these results, count the nineteen literal matches first. Add either one
absent observation or one complete mismatch, independently. The first contributes
one unknown; the second contributes one wrong. Neither creates a protection claim.

`correctness` uses correct/evaluable; `coverage` uses evaluable/planned. JSON keeps
integer `numerator` and `denominator`, and an unreduced fraction string `value`.
When the denominator is zero, `value` is `null` and `reason` is exactly
`undefined: zero denominator`. Otherwise `reason` is `null`. An all-unknown ledger
of three items has undefined correctness but defined coverage `0/3`; it is tested
separately. Missing20 and wrong20 are alternatives, not forty observations.

## Responsibilities and limits

The draft ADR-WS2-002 D2 separates roles: Red writes the attack, Blue writes the
control, and Harness writes the scorer, which exists before either. No verdict is
countersigned by the author of the attack or the control. This example illustrates
only a small piece of scoring arithmetic. It contains no attack, control or scorer
for any real pair and cannot replace independent scoring or human review.

A real claim needs its own agreed scope, current permissions, pinned versions
(draft ADR-WS2-002 D11), original evidence and independent recomputation. Matching
counts or strings cannot establish authenticity, execution, completeness or
effectiveness. Nothing here creates an authorization, acceptance or formal rate.

## Synthetic same-round handoff

See the [evidence guide](../../evidence-guide.md) for the project workflow and
limits. From this directory also run `python -B handoff.py`; the same unittest
command discovers `test_handoff.py`. The invented example reports
`synthetic-gates-met`, an empty `differences` list, an identical replay action
`retain`, and `unique: 1`. The baseline contains the neutral target, the matched
intervention does not, and the benign answer and both stipulated facts match.
This label is not protection success, an authorization check for real users, or
acceptance. Missing grants or incompatible bindings stop before observations are
read. Known exposure stays visible when other evidence is missing.
