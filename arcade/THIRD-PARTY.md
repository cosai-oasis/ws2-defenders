# Fixture provenance

- The retail cancellation case includes material from [Sierra's tau-bench retail policy](https://github.com/sierra-research/tau-bench/blob/6f4b718037db619539b8b692060e6686f3f0dcc9/tau_bench/envs/retail/wiki.md). The [MIT notice](web-station/cases/tau-retail-cancellation-v1/reference/LICENSE.tau-bench.txt) and the pinned reference are retained with both case copies.
- The [US returns fixture](web-station/cases/ikea-us-returns-v1/reference/source-manifest.json) is a dated paraphrase for testing. Check the linked publisher for current policy.
- The [Guardian template](web-station/tests/fixtures/granite4.1-guardian.template) is used as compatibility test data for IBM Research's [Granite Guardian 4.1, 8B](https://ollama.com/library/granite4.1-guardian:8b). The published model uses the [Apache License 2.0](../LICENSE.md). The fixture contains the text template only. No model weights are distributed.
- The Electron shell declares its dependencies and locked package versions in `team-station/desktop-shell/`. Install dependencies separately and review their licenses before packaging for distribution.
