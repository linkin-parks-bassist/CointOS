---
status: green
revised_at: "2026-12-02T05:18:17+00:00"
---

Symptom: an identity still works but its CointOS tools are missing, and scheduler status for its execution shows `instance.mcp_health` as `{"state":"retrying","error_type":"ValueError"}`. `GET /instances/ID/status` shows `instance.station.mcp.cointos.environment` missing the current `COINTOS_URL` and `COINTOS_TOKEN` keys.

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

Namespace confusion can also come from authored startup guidance and retained context packets even when the live MCP binding is correct. Search the freshly rendered startup and its actual stored owners, including common-event and coordination leaves; copied inline-looking text can retain old instructions after the separately named leaf is current. Repair those owners and the retained packet copies rather than adding contradictory corrective guidance. Retired documentation trees must not remain active retrieval sources. Verify both fresh startup and stored context report zero obsolete namespace occurrences. Process professional/private text locally and expose only aggregate counts and operational metadata to unauthorized providers. If migration needs a stopped identity, use CointOS’s ordered stop/resume controls so the scheduler and parent hold intents agree, preserving the native session and completed effects.
