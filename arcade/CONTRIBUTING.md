# Develop ARCADE

Start at the [station quickstart](README.md). Work from `arcade/` inside a fork of `cosai-oasis/ws2-defenders`. Follow [WS2 contributing](../CONTRIBUTING.md), including prior discussion, applicable contributor agreements and maintainer review. Create a feature branch from current upstream `main`. Keep changes under `arcade/`.

## Find your code

| Contribution | Start with | Focused test file in `web-station/tests/` |
| --- | --- | --- |
| Red material parsing and version selection | `cloud_imports.py`, `cloud_replay.py`, `cloud-ui/app.js` | `test_role_ux_materials.py` |
| Blue interventions and normal-answer quality | `cloud_replay.py`, `granite_guard.py`, `cloud-ui/` | `test_role_missions.py` |
| Harness receipt verification, replay and deduplication | `cloud_packages.py`, `cloud_runs.py`, `cloud_replay.py` | `test_role_ux_delivery.py` |
| Sessions and isolation | `cloud_members.py`, `cloud_workspace.py` | `test_shared_round_acceptance.py` |

Use Python 3.12. The station uses only the standard library. The full build-resource checks also require Pillow. Install test dependencies in a virtual environment outside the checkout. Use Node.js 24 for the JavaScript checks.

```sh
python -B -m unittest discover -s web-station/tests -p test_role_missions.py
python -B tools/run_station_regression.py --job native
python -B -m unittest discover -s tests
python -B -m unittest discover -s examples/offline-evidence
python -B tools/check_packaging_branding.py
node --check web-station/cloud-ui/app.js
```

Use a clean shell without any private audit paths or provider credentials. Keep Python assertions enabled. The native suite uses temporary synthetic cases. It excludes the separate Linux container witness. Inspect skipped tests before claiming coverage. The Linux witness requires a separately provisioned, approved container environment. No live model or remote job is required for the local MVP.

## Browser verification

For an optional local run, use a trusted localhost certificate, Node.js 24, Playwright and Microsoft Edge. Install Playwright outside this repository. Set `NODE` and `EDGE` to executable paths, `PW` to the Playwright package directory containing `package.json`, `CERT` and `KEY` to the local TLS files, and `OUTPUT` to a new private directory outside the checkout. Use a fresh output path for every run. The scripts save local test evidence there. Keep these files private.

```sh
ARCADE_SHARED_SUITE=role-shared python -B web-station/tests/harness_replay_acceptance.py --shared "$OUTPUT" "$NODE" "$PW" "$EDGE" "$CERT" "$KEY"
ARCADE_SHARED_SUITE=role-verdict python -B web-station/tests/harness_replay_acceptance.py --shared "$OUTPUT-verdict" "$NODE" "$PW" "$EDGE" "$CERT" "$KEY"
```

These are POSIX shell examples. In PowerShell set `$env:ARCADE_SHARED_SUITE` before each Python command. Leave `ARCADE_SHARED_SOURCE` unset to use the registered fixture for each suite. The first suite exercises shared state, history, authorized submission and retries. The second compares the partial and full views to a fresh recomputation. On Windows the following additional check exercises local submission and duplicate package import.

```sh
python -B web-station/tests/sponsor_station_rehearsal.py "$NODE" "$PW" "$EDGE" "$CERT" "$KEY"
```

For eight synthetic rounds with the real browser UI, set the five environment variables below to private output, Playwright package directory, Edge path, trusted certificate and matching key. Run from the same folder, using a new output location each time.

```sh
ARCADE_A141_EVIDENCE="$OUTPUT-eight" ARCADE_A141_PLAYWRIGHT="$PW" ARCADE_A141_BROWSER="$EDGE" ARCADE_A141_CERT="$CERT" ARCADE_A141_KEY="$KEY" python -B -m unittest discover -s web-station/tests -p test_a141_replay.py -v
```

A skipped browser case means the opt-in configuration was absent. The full browser test checks eight sealed rounds, 80 events, consent, inbox delivery and re-import. For a standalone evaluation of the paired scoring code, see the [offline self-checks](web-station/tools/paired-policy-eval/README.md).

## Submit

Use synthetic inputs. Include a short explanation, commands run and any untested paths. Check `git diff --cached --stat` and inspect the staged patch before opening a PR against WS2 `main`. Keep private data, machine settings, invitations, screenshots, transcripts, receipts, models and run outputs out of source control. Report missing evidence separately from wrong answers. A simulator check cannot verify human onboarding or real model behavior.
