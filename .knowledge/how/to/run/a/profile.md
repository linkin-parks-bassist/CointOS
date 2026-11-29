---
status: green
revised_at: "2026-11-26T16:30:23+11:00"
---

A profile has separate event/runtime roots under ~/.local/state/agent-events/NAME and ~/.local/state/agent-runtime/NAME, private JSON config and port environment files under ~/.config, and agent-events@NAME.service / agent-runtime@NAME.service user units. Unlike the disposable trial units, these templates support explicit boot enabling. Runtime workers survive controller replacement; stop executions explicitly before stopping a whole profile.

examples/install_profile.py accepts --name, --bundle, --endpoint, required --location local|hosted, --model, --runtime-port and --events-port. --backend names the endpoint binding; --global-tree selects its authorized knowledge root; --api-key-env and --session-header configure controller authentication and stable provider session headers. Existing private environment entries survive installation. It installs matching configs and checked-in units, starts both controllers, validates and stages a portable bundle. It does not activate sources or enable boot autostart itself. Configuration differences refuse instead of silently replacing a running profile's settings. A controller backend may explicitly declare body_defaults and message_prefix_field for a provider's metadata extension; credentials use api_key_env and remain in its private environment file.

Use agent-console --profile NAME status, replies, tui --popup, monitor --popup, pause, resume, start or stop. agent-trial is an alias of the same console; both default to the installed cointel profile. start uses existing file-backed configuration and never releases an agent pause/stop hold or generates a gateway bootstrap. --identity selects an identity when a profile has several. The console reads installed profile configuration and uses public HTTP; it does not import scheduler internals. The live monitor includes configured event-window counts and the runtime's last retained message-prefix boundary when available.

For spawned jobs, default_local_backend selects the preferred local binding. The runtime must expose a local binding even when the parent uses hosted inference; a hosted-only profile refuses omitted-backend spawning. how/do/spawned/agents/choose/defaults/and/report/lifecycle.md owns deterministic fallback, frozen admission, controls and grants. Open /dashboard for direct loopback read-only visibility; agent-dashboard --profile NAME enables authenticated controls. how/to/view/the/trial.md owns viewer behavior.

For a clean hosted trial, an explicit station knowledge:false omits the native knowledgetrees MCP; no duplicate knowledge facade is exposed through agent-events. tools:[] disables native filesystem tools while retaining the scoped event MCP. This does not grant old archives or unrelated user data.

For source ownership transfers, the profile's migration.json config drives handoff/rollback; how/to/transfer/transport/ownership.md owns those preconditions. Source-specific data stays in import adapters, not the service templates or console.
