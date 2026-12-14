---
status: green
revised_at: "2026-12-14T08:43:26+00:00"
---

Install with Python 3.11+ using `python3 -m venv .venv` and `.venv/bin/pip install -e .`. The runner uses the standard OpenCode executable, defaulting to ~/.opencode/bin/opencode. A config opencode_binary may override that path. Personal and managed launchers share the official installation; updates require no source version edits or retained old binaries. Preflight does not parse or require an exact version string. Native protocol fixtures qualify compatibility. Do not use a shell wrapper that resets XDG directories.

Public system documentation is included in wheels; `cointos_scheduler.system_knowledge.root()` selects the verified checkout tree or installed knowledge_tree. The `cointos` owner how/do/agents/access/installed/system/knowledge.md defines automatic agent access and its privacy boundary.

Edit examples/runtime.json with actual endpoint/model names. A request backend declares mode=request and location=local or hosted; url is the base ending before /chat/completions. Lemonade commonly uses /api/v1. Credentials are controller environment variables referenced by api_key_env; do not put secrets in config. Run:

```bash
.venv/bin/cointos-scheduler serve --root ~/.local/state/cointos-scheduler --config examples/runtime.json
```

The default authenticated controller is 127.0.0.1:4210. Its root contains a private token, SQLite receipts, controller config and per-instance native stores. Retain the same address, state root and backend/model binding across replacement. Only one controller may own a root. Stop/delete is explicit; controller shutdown leaves agent workers alive.

Use `cointos-scheduler call ACTION --token-file ~/.local/state/cointos-scheduler/token --json JSON` for POST; omit --json for GET. For example POST instances with {"id":"helper","backend":"local","station":{"directory":"/absolute/existing/workspace","tools":["read"]}}, then instances/helper/inputs with {"id":"job1","text":"Inspect the workspace"}. GET instances/helper/requests or instances/helper/events to observe receipts. The authenticated `instances/ID/status` response includes private instance/station launch configuration; process it locally and print only whitelisted phase/progress fields, never its raw instance object. Python client.watch supports cursor-based SSE. Pause/resume/stop/delete are POST instances/helper/ACTION with {}. Resume releases explicit pause/stop holds; eligible interrupted work otherwise recovers automatically. It never certifies uncertain external effects. Omitted tools/filesystem_roots are permissive. Explicit filesystem_roots requires Linux Landlock ABI 3+; protected forbidden_roots masks require bubblewrap. how/does/native/station/confinement/preserve/cwd/and/history.md defines permissions, independent cwd and retained-session relocation.

The `cointos` package owns profile orchestration. systemd/cointos-scheduler@.service runs named profiles with KillMode=process, preserving native workers across controller replacement; enable selected profiles explicitly for boot. Disposable trials have separate units and never inherit production ownership. how/do/scheduler/workers/adopt/code/updates.md owns the difference between preserving processes and loading new worker code.

For independently running OpenCode clients, `python -m cointos_scheduler.local_client` configures a local provider; cointos-private launches a transient private local client. Both use driver:external rather than creating another managed daemon. how/do/external/clients/use/scheduler/inference.md owns setup arguments, credential binding and storage/lifetime boundaries.

For terminal visibility, `cointos-scheduler attach INSTANCE --root STATE_ROOT` opens the existing native TUI. how/to/view/a/native/agent/session.md owns credentials, client/session identity and lifetime. The `cointos` trial command provides explicit popup and live monitor views.

Native step backends use mode=step, location=local, adapter=cointos_scheduler.control_socket, url or socket, model and namespace. See [[how/to/configure/scheduler/backend/tuning/profiles.md]]. cointos-inference can supervise Halogen. how/does/the/scheduler/own/native/local/inference.md owns engine setup, cache recovery, scheduler controls and qualification. Request-only APIs cannot provide safe token-boundary preemption.
