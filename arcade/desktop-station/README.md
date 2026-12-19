# Local Experiment desktop application

From `arcade/` run `python -B desktop-station/launcher.py` with Python 3.12 and Tk on a supported desktop. Use the launcher's explicit local setup for your operating system. Inspect any trust request before accepting. Never disable certificate verification.

This application keeps a private local workspace. Separate installations require explicit export, private transfer and import through Harness. For three browser profiles sharing a single case, start the [shared web station](../README.md). Review the [configuration kit](../docs/CONFIG-KIT.md) for supported upload formats.

For native packaging inspect `build.py --help` on the target OS. Use an isolated build environment and a new output directory outside the repository. The canonical icons live under `team-station/assets`. Run `python -B tools/check_packaging_branding.py` from `arcade/` first. The repository provides development sources. Build, signing, installation and machine-specific trust checks are separate steps.
