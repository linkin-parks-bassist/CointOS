---
status: green
revised_at: "2026-11-29T22:01:30+11:00"
---

Setting `"opencode_discovery": true` (or a dict with XDG/binary/provider overrides) in a profile's scheduler config discovers all models available in the user's OpenCode installation via `opencode --standalone models` at controller startup, and `POST /backends/discover` refreshes them live without restarting `cointos-scheduler`.

Each discovered `provider/model` (excluding self-referential `cointos`, `runtime`, and `runtime-local` providers) is registered as a `mode: "opencode"` backend without overwriting explicitly configured backends. Local providers such as `Lemonade` (or any custom provider in `opencode.json` with a loopback `baseURL`) are marked `location: "local"`; cloud providers (`github-copilot`, `opencode-go`, `deepseek`, `inco`, `opencode`) are marked `location: "hosted"`, preserving `local_only` disclosure enforcement.

When a worker starts on a `mode: "opencode"` backend, `cointos_scheduler/worker.py` configures native `provider/model` selection and calls `discovery.sync_credential` to copy only the single matching `credential` row (`WHERE integration_id = ?`) from the user's `opencode.db` into the worker's isolated `data/opencode/opencode.db`, never copying sessions or other providers' credentials.

Evidence: `cointos_scheduler/discovery.py`, `cointos_scheduler/model.py`, `cointos_scheduler/worker.py`, `cointos_scheduler/service.py`; `tests/scheduler/test_opencode_discovery.py` (4 unit tests) plus a live disposable `github-copilot/gemini-4-neon` smoke run through `cointos-scheduler`.
