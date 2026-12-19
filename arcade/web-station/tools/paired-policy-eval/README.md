# Offline policy evaluation

The optional evaluation tools are separate from station startup. From `arcade/` check the schedule, citation rubric and human review logic with synthetic input and no inference.

```sh
python -B web-station/tools/paired-policy-eval/run.py --self-check
python -B web-station/tools/paired-policy-eval/rescore.py --self-check
python -B web-station/tools/paired-policy-eval/apply_human_review.py --self-check
```

Each stage has a distinct purpose. The paired runner preserves question, fragment order and seed across models. The citation checker preserves the original strict outcome and separates formatting, suspected spelling errors and support. The human review tool validates an entire four-item batch and preserves measured latency.

The archived protocol uses pinned versions and expected reconciliation counts. Its historical regrading commands require matching private inputs and stop on a mismatch. Those inputs are excluded from this distribution. Use the self-checks above for a clean checkout. Reports and review forms are generated locally in Traditional Chinese. Keep individual results, identity maps, human decisions and model credentials private.
