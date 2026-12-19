# Optional Open WebUI station

Use the [shared station](../web-station/README.md) for the three-role SAFE workflow. This directory also provides the shared icons, role templates, phrase filter, desktop shell and an alternative Open WebUI integration. Keep their stores separate.

## Entry points

- `arcade_app.py` opens the local Tk interface with setup, checks and experiment controls.
- `Initialize.ps1` prepares local configuration. Inspect paths first and use a private working copy outside the source tree. Do not share generated settings.
- `Start-OpenWebUI.ps1` and `Stop-OpenWebUI.ps1` manage the optional Docker-based variant. Review Compose service definitions and the existing volumes before running it.
- `tools/build_release.py` creates an archive from its explicit distribution inputs. Provide a new output ZIP path outside the repository.

Review [team access](TEAM-ACCESS.md) and [VM readiness](VM-READINESS.md) before multi-user operation. Do not commit private state or export it with source.
