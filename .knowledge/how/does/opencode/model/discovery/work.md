---
status: green
revised_at: "2026-12-04T06:53:26+00:00"
---

Setting `"opencode_discovery": true` (or a dict with XDG/binary/provider overrides) in a profile's scheduler config discovers models available in the user's OpenCode installation via `opencode --standalone models` at controller startup, and `POST /backends/discover` refreshes them live without restarting `cointos-scheduler`.

OpenCode discovery registers `provider/model` entries without replacing explicit backend definitions. Because the model list can describe downloadable local recipes, it does not establish that weights are installed. Cointel discovers hosted choices with `include_local: false` and excludes `opencode` to prevent paid Personal usage. `opencode-go` remains available. Discovery excludes self-referential runtime providers and treats known local or loopback providers as local.

When `github-copilot/*` models are discovered and a Copilot credential is present in `source_db`, `discovery.copilot_integrator_models` queries `https://api.githubcopilot.com/models` (or a configured HTTPS `baseURL`) with `Copilot-Integration-Id: opencode` and redirect suppression so bearer credentials never cross redirects. Discovery retains only Copilot models present in that integrator catalog whose `policy.state` is unset or `enabled`, excluding catalog entries such as `gpt-5.4-nano` or `claude-fable-5` that GitHub Copilot rejects for the `opencode` integrator. Network errors, missing credentials, or empty payloads fail open to preserve the OpenCode list, and `opencode_discovery.verify_copilot_models: false` disables the live filter.

Workers keep an isolated `data/opencode/opencode.db`; sessions, message history, and other providers are never copied. At native session setup, `discovery.credential_baseline` records the selected provider credential's ID, revision, and digest (never the secret text), then `discovery.sync_credential` writes that single row only when the isolated row is absent or older. The target is re-read and updated in one `BEGIN IMMEDIATE` transaction conditional on the observed `time_updated`, so a racing native refresh is preserved while a different account ID fails closed with `CredentialAccountMismatch`.

When the native server stops, `worker._reconcile_credentials` calls `discovery.reconcile_credential`. It adopts the worker's refreshed row back into canonical via `BEGIN IMMEDIATE` compare-and-swap when canonical matches the baseline digest or when the worker row is strictly newer than an advanced canonical revision, returning `canonical-advanced` untouched for older or equal copies. This CAS guard still leaves concurrent refreshes across live workers unserialized; fresh jobs rely on router-approved alternatives under how/does/the/model/router/recover/from/an/unusable/first/response.md.

Evidence: `cointos_scheduler/discovery.py`, `cointos_scheduler/model.py`, `cointos_scheduler/worker.py`, `cointos_scheduler/service.py`, and `tests/scheduler/test_opencode_discovery.py` (covering Copilot integrator filtering, fail-open behavior, opt-out, stale-target no-clobber, racing-native-refresh no-clobber, account-mismatch fail-closed, CAS adoption, and worker settings).
