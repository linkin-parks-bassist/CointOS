---
status: green
revised_at: "2026-12-03T00:03:53+00:00"
---

Setting `"opencode_discovery": true` (or a dict with XDG/binary/provider overrides) in a profile's scheduler config discovers all models available in the user's OpenCode installation via `opencode --standalone models` at controller startup, and `POST /backends/discover` refreshes them live without restarting `cointos-scheduler`.

Each discovered `provider/model` (excluding self-referential `cointos`, `runtime`, and `runtime-local` providers) is registered as a `mode: "opencode"` backend without overwriting explicitly configured backends. Local providers such as `Lemonade` (or any custom provider in `opencode.json` with a loopback `baseURL`) are marked `location: "local"`; cloud providers (`github-copilot`, `opencode-go`, `deepseek`, `inco`, `opencode`) are marked `location: "hosted"`, preserving `local_only` disclosure enforcement.

Workers keep an isolated `data/opencode/opencode.db`; sessions, message history, and other providers are never copied. At native session setup, `discovery.credential_baseline` records the selected provider credential's ID, revision, and digest (never the secret text), then `discovery.sync_credential` writes that single row only when the isolated row is absent or older. The target is re-read and updated in one `BEGIN IMMEDIATE` transaction, and the UPDATE is conditional on the observed `time_updated`, so a native refresh racing this copy is not clobbered. A newer isolated row is left alone. A row for a different account ID fails closed with `CredentialAccountMismatch`; the worker is marked `configuration_error` and does not continue on the old account.

When the native server stops, `worker._reconcile_credentials` calls `discovery.reconcile_credential`. It adopts the worker's refreshed row back into the canonical database only when the canonical row still matches the captured baseline digest, using a `BEGIN IMMEDIATE` compare-and-swap. If another writer advanced canonical first, it returns `canonical-advanced` and leaves canonical untouched. This repairs stale clobber and stale-worker overwrite in both directions.

The CAS guard does not serialize refreshes while multiple independent workers are live. With `native_credentials` configured, OpenAI workers instead resolve through the canonical stock OpenCode source and seed before startup; [native credential delegation](../../../the/opencode/oauth/refresh/authority/work.md) owns configuration, account fencing, native RPC and cutover. This uses supported plugin APIs and keeps session databases isolated. The older refresh-only-hook prototype is not required or deployed.

Evidence: `cointos_scheduler/discovery.py`, `cointos_scheduler/model.py`, `cointos_scheduler/worker.py`, `cointos_scheduler/service.py`; `tests/scheduler/test_opencode_discovery.py` covers stale-target no-clobber, racing-native-refresh no-clobber, fail-closed account mismatch, CAS adoption, canonical-advanced refusal, unchanged-worker refusal, worker reconciliation wiring, and the original discovery/worker settings tests. These are mechanism tests; they do not establish sustained concurrent-refresh safety or live provider outage recovery.
