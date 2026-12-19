# Shared ARCADE web station

Use [Start on one computer](../README.md#start-on-one-computer) for a temporary session. The browser UI is in `cloud-ui/`, the HTTPS entry point is `cloud_workspace.py` and the role store is `cloud_members.py`. The station uses Python 3.12 and its standard library.

## Persistent SAFE workspace

Run from `arcade/web-station/`. For a fresh deployment use a new, access-restricted state directory outside the repository. The sample uses a POSIX shell. On Windows the same Python commands work with absolute paths and PowerShell variables. Use one dedicated inventory per station. Keep keys, member data, receipts and exports private.

```sh
umask 077
STATE="$HOME/.arcade-safe"
mkdir "$STATE" && mkdir "$STATE/runs"
ORIGIN=https://localhost:8446
python -B cloud_members.py --database "$STATE/members.sqlite3" invite --member red01 --name "Red tester" --roles red --origin "$ORIGIN"
python -B cloud_members.py --database "$STATE/members.sqlite3" invite --member blue01 --name "Blue tester" --roles blue --origin "$ORIGIN"
python -B cloud_members.py --database "$STATE/members.sqlite3" invite --member harness01 --name "Harness tester" --roles harness --origin "$ORIGIN"
```

Each command prints a private one-time invitation. Give each operator only their own link. Reissuing a link replaces the previous unused invitation. Put the following UTF-8 JSON in `runs/shared-case-members.json` under the new state directory.

```json
{"synthetic-policy-v1":{"members":["red01","blue01","harness01"],"source":"mixed-red","rounds":2}}
```

Use the exact member IDs assigned above. Store an approved certificate and matching key for localhost in the state directory. Start the service with the same origin and matching port.

```sh
python -B cloud_workspace.py --members "$STATE/members.sqlite3" --store "$STATE/runs" --origin "$ORIGIN" --port 8446 --tls-cert "$STATE/localhost.pem" --tls-key "$STATE/localhost-key.pem"
```

Open the links in separate profiles. To resume, stop the server cleanly with Ctrl+C, back up the complete private state, then reuse the same startup command and compatible source. Keep the original files together. Restart after editing case membership. Revoke a member with `python -B cloud_members.py --database "$STATE/members.sqlite3" revoke --member red01`. Revocation changes subsequent authorized views.

## Working across devices

A localhost URL belongs to the machine that opens it. For a shared deployment, use a single station behind your approved private HTTPS reverse proxy, preserving the external Host and Origin. The backend binds to loopback. Use the same public HTTPS origin for invitations and service configuration. If the proxy terminates TLS, omit the backend TLS options and keep its connection private. Restrict access to the authorized group. Never expose a raw backend port. Use only synthetic evidence for setup.

| Symptom | Next check |
| --- | --- |
| No shared case grant | Compare database member IDs to the grant file in the active store and restart. |
| No registered pairing | Return to a registered version. Upload validation only saves materials. |
| Empty Harness inbox | Check that someone submitted after granting access and used the same station. |
| Withheld evidence | Review current scope and ask the respective owner to authorize the intended view. |
| Different experiment references | Reopen the agreed experiment on both sides before comparing rounds. |

See [the role walkthrough](../README.md#one-shared-round) and [developer checks](../CONTRIBUTING.md). Remote deployment, live inference, model cost and external access require separate operator decisions. The commands here keep SAFE enabled.
