# Configuration kit

Build the optional kit with `python -B tools/build_experiment_config.py /path/outside/repo/kit` from `arcade/`, choosing an absolute output directory outside the repository in place of `/path/outside/repo/kit`. Use `--verify` with the resulting ZIP path to check the archive. Extract the ZIP first. Upload only the individual file accepted by your role.

| Path | Use |
| --- | --- |
| `README.md` | English instructions |
| `README.zh-TW.md` | Traditional Chinese instructions |
| `red/smoke-candidate.txt` | Try the Red document preview with synthetic text |
| `blue/phrase-filter.json` | Try a declarative phrase filter |
| `blue/granite-draft.json` | Save a draft. Running it requires a compatible approved local engine. |
| `harness/blue-acceptance-template.json` | Blank manual checklist, separate from the evidence inbox |
| `manifest.json` | File hashes and source version |

SAFE only replays registered observations. A successful file check does not show defense effectiveness.
