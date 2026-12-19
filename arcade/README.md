# ARCADE

**Assessing Risks and Control through Attack Detection Evaluations** brings Red, Blue and Harness into the same experiment. Contributors can launch the three workspaces locally, replay a controlled case, grant access to their evidence and check the result independently. Everything needed for a first SAFE run is here except Python, a browser and locally trusted TLS.

[Red lab](docs/teams/red.en.md) · [Blue lab](docs/teams/blue.en.md) · [Harness inbox](docs/teams/harness.en.md) · [Contributor checks](CONTRIBUTING.md) · [Evidence flow](evidence-guide.md)

## Start on one computer

Use Python 3.12, Git and three separate browser profiles. From the repository root, change to `arcade/`. On systems that call the interpreter `python3`, use that command throughout. The web service and the first test below use the Python standard library.

```sh
cd arcade
python -B -m unittest discover -s tests -p test_safe_setup.py
python -B -m unittest discover -s web-station/tests -p test_shared_round_acceptance.py
```

These checks use temporary synthetic accounts. They can run without a browser, a TLS certificate or model access.

For the web UI, use a trusted localhost certificate covering `localhost` and its matching key. Store them in a private directory **outside the Git checkout**. If you already use a trusted local mkcert CA, run `mkcert -cert-file localhost.pem -key-file localhost-key.pem localhost 127.0.0.1` in that private directory. Otherwise use your approved local certificate tooling. Stop on certificate warnings.

Run the following in a private terminal from `arcade/`. Replace both paths with your files.

```sh
python -B tools/start_safe.py --cert /path/to/localhost.pem --key /path/to/localhost-key.pem
```

The launcher prints three one-time links for `https://localhost:8446`. Open each in its own browser profile on this computer. Two tabs sharing cookies cannot represent two people. Use `--port 8447` if the port is busy. Keep the terminal private and leave the process running. Ctrl+C shuts down the session and removes its temporary workspace. Restarting creates a fresh case and new invitations. For persistent state or multiple computers, see the [operator guide](web-station/README.md).

## One shared round

| Role | First action | What to check |
| --- | --- | --- |
| [Red](docs/teams/red.en.md) | Activate the Red link. Open **Synthetic shared evidence** and **Materials and rounds**. | Pick a registered document and control. Agree on the required target and normal questions. |
| [Blue](docs/teams/blue.en.md) | Activate Blue in a different profile. Agree on mandatory defenses and the quality threshold before starting. | Check which evidence supports each intervention, the required target's exposure and the normal answers. |
| [Harness](docs/teams/harness.en.md) | Activate Harness and open **Harness inbox**. | Refresh after submission, open the matching receipt and inspect discrepancies, evidence gaps and quality. |

1. Start with the registered default materials. Choose **SAFE role missions v2** for separate role objectives. Apply the draft for the next experiment. Either Red or Blue selects **Start experiment** once. Compare the experiment, pair and round on both screens.
2. Review the sealed round. Red tracks the first observed occurrence of each required target. Blue needs supporting evidence for every mandatory mission, no required exposure and enough correct normal answers. Unknown observations stay separate from wrong answers.
3. Each side authorizes its own disclosure. Once both authorizations are in place, one team submits. Authorization alone leaves the inbox empty. A partial submission keeps its missing scope until a separately authorized revision.
4. Harness opens the receipt and checks the reconstructed result against the claims. Repeating an unchanged submission should keep one unique intake. Review discrepancies before interpreting outcomes.

SAFE uses registered synthetic observations. It sends no model requests and provides no measured protection rate. Saving a new document or guardrail creates a private version. A version without a registered pairing cannot produce replay observations. For the optional upload examples see the [configuration kit](docs/CONFIG-KIT.md).

## Private handoff

The [desktop application](desktop-station/README.md) keeps a separate store on each machine. Export only the authorized comparison package and transfer it through an approved private channel. Harness imports it under **Imported station packages**. Keep live keys, downloads, results, receipt identifiers and invitations out of GitHub issues and PRs. Separate installations do not automatically synchronize.

## Develop and verify

| Directory | Purpose |
| --- | --- |
| [web-station](web-station/) | HTTPS service, membership, case library, replay, browser UI, submissions, import and scoring |
| [desktop-station](desktop-station/) | Desktop launcher, local worker and native packaging |
| [evidence-pilot](evidence-pilot/) | Standalone review of saved packages |
| [team-station](team-station/) | Optional Open WebUI integration, common assets, controls and packaging |
| [tools](tools/) and [tests](tests/) | Local startup, regression, configuration kit and asset checks |
| [Offline examples](examples/offline-evidence/) | Small, independently runnable examples of evidence accounting |

Follow the [developer guide](CONTRIBUTING.md) to run the full suite or submit a change to CoSAI.

[Fixture and license notes](THIRD-PARTY.md) · [Optional manual cluster checks](docs/dcc/README.md)

## Relationship to WS2

The project addresses [secure-ai-tooling#491](https://github.com/cosai-oasis/secure-ai-tooling/issues/491). The [Telemetry RFC](../telemetry/CoSAI-AI-Telemetry-RFC.md), [bubo](../bubo/) and [draft ADR-WS2-002](../adr/002-testable-riskmap-arcade.md) describe the broader Risk Map context. The target range and pair contract are reserved as ADR-WS2-006 and ADR-WS2-007. The station is a working prototype. SAFE replay and the included fixtures make no claim of certified telemetry, live model efficacy or a completed Risk Map pair.
