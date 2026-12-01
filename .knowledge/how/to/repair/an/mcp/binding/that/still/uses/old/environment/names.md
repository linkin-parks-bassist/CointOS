---
status: green
revised_at: "2026-12-01T17:22:52+11:00"
---

Symptom: an identity still works but its CointOS tools are missing, and scheduler status for its execution shows `instance.mcp_health` as `{"state":"retrying","error_type":"ValueError"}`. `GET /instances/ID/status` shows `instance.station.mcp.cointos.environment` containing superseded keys such as `AGENT_EVENTS_URL` and `AGENT_EVENTS_TOKEN`.

Cause: the station payload is frozen into the execution when it is created or rebound, and the scheduler reuses it across controller restarts. An execution bound before a credential-environment rename keeps the old keys. The current `cointos.mcp` reads `COINTOS_URL` and `COINTOS_TOKEN`, so it starts without an endpoint or token and exits before serving tools.

Diagnose by comparing the stored station environment with the current names, not by reading the native transcript. A healthy execution of the same code shows `COINTOS_URL` and `COINTOS_TOKEN`.

Repair by rebinding the identity with the same backend and the registered station id, under a new stable operation id:

```bash
cointos-service call identities/IDENTITY/binding \
  --url http://127.0.0.1:PORT \
  --token-file ~/.local/state/cointos/PROFILE/token \
  --json '{"id":"rebind-mcp-env-TIMESTAMP","backend":"BACKEND","station":"STATION"}'
```

Pass the profile's actual `COINTOS_PORT` with `--url`; the CLI defaults to 4220 while the installed cointel profile listens on 4222. Pass `station` explicitly: without it the applied change may reuse the frozen `runtime_binding` instead of regenerating the station. The rebind calls `station_binding`, which writes the current `COINTOS_*` environment.

Verify `mcp_health` becomes `healthy` and the stored environment contains `COINTOS_URL`/`COINTOS_TOKEN` for every active instance. An idle `completion:explicit` ephemeral with no events object is not a live identity; rebind or stop it explicitly rather than assuming the persistent-agent repair covered it.

A context flush can replace an execution around the same time and produce a fresh native session; that is the flush mechanism, not evidence about the MCP repair.


A binding repair does not replay work the agent already completed without tools; `how/to/recover/events/an/agent/never/answered/after/an/mcp/outage.md` owns that recovery.
