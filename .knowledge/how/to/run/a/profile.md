---
status: green
revised_at: "2026-12-04T04:33:47+00:00"
---

A profile has separate CointOS and CointOS Scheduler roots under ~/.local/state/cointos/NAME and ~/.local/state/cointos-scheduler/NAME, private JSON config and port environment files under ~/.config, and cointos@NAME.service / cointos-scheduler@NAME.service user units. Unlike the disposable trial units, these templates support explicit boot enabling. Scheduler workers survive controller replacement; stop executions explicitly before stopping a whole profile.

examples/install_profile.py accepts --name, --bundle, --endpoint, required --location local|hosted, --model, --scheduler-port and --cointos-port. --backend names the endpoint binding; --global-tree selects its authorized knowledge root; --api-key-env and --session-header configure controller authentication and stable provider session headers. Existing private environment entries survive installation. It installs matching configs and checked-in units, starts both controllers, validates and stages a portable bundle. It does not activate sources or enable boot autostart itself. Configuration differences refuse instead of silently replacing a running profile's settings. A controller backend may explicitly declare body_defaults and message_prefix_field for a provider's metadata extension; credentials use api_key_env and remain in its private environment file.

Use cointos-console --profile NAME status, replies, tui --popup, monitor --popup, pause, resume, start or stop. cointos-trial is an alias of the same console; both default to the installed cointel profile. start uses existing file-backed configuration and never releases an agent pause/stop hold or generates a gateway bootstrap. --identity selects an identity when a profile has several. The console reads installed profile configuration and uses public HTTP; it does not import scheduler internals. The live monitor includes configured event-window counts and the scheduler's last retained message-prefix boundary when available.

For spawned jobs, `default_local_backend` sets the preferred local binding. `require_explicit_spawn_backend: true` makes agent-tool spawns require an exact backend ID. The installed `cointel` profile enables it. Internal and legacy callers may still use omission or `auto` to select local inference. See [[how/to/route/a/spawned/agent/to/a/model/backend/when/backend/is/omitted/or/auto.md]] for backend selection and [[how/do/spawned/agents/choose/defaults/and/report/lifecycle.md]] for admission and grants. Open /dashboard for direct loopback read-only visibility; cointos-dashboard --profile NAME enables authenticated controls. how/to/view/the/trial.md owns viewer behavior.

For a clean hosted trial, an explicit station knowledge:false omits the native knowledgetrees MCP; no duplicate knowledge facade is exposed through cointos. tools:[] disables native filesystem tools while retaining the scoped event MCP. This does not grant old archives or unrelated user data.

For source ownership transfers, the profile's migration.json config drives handoff/rollback; how/to/transfer/transport/ownership.md owns those preconditions.
