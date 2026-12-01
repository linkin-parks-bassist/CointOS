---
status: green
revised_at: "2026-12-01T17:08:41+11:00"
---

worker.settings writes native mcp.servers configuration and translates enabled into disabled. Native timeout objects must not be placed in legacy mcp.<server> configuration: OpenCode 2.4.1 logs a normalization warning and skips that entry. The contract is https://opencode.ai/docs/mcp-servers.

A binding that predates a credential-environment change fails before native registration starts; `how/to/repair/an/mcp/binding/that/still/uses/old/environment/names.md` owns that repair.

Before the first prompt captures its tools, initialize_mcp lets native MCP startup settle in the exact station directory. It waits only for configured enabled entries to appear and leave connecting/pending, within the existing startup_seconds window. Failed/authentication-required servers do not prevent execution; transport errors or an elapsed startup window leave background recovery responsible. There is no manual-resume requirement or exact-version gate. A connected registration alone does not qualify successful native tool invocation.

Each worker then checks connection metadata every 15 seconds independently of inference. reconcile_mcp scopes every catalog, PUT and connect request with location[directory]. Missing enabled names are restored; existing failed/disabled registrations reconnect. Healthy registrations and explicitly disabled configuration are left unchanged. Pending/authentication states stay visible without replacement or authentication bypass. Restoration verifies connected status. Native disconnect retains registration; generated sequential PUT/disconnect/connect tests preserve both server registrations rather than replacing the catalog.

Transitions publish sanitized instance.mcp_health and mcp.health events, containing healthy/retrying, exception class and optional HTTP status. Repeated identical health does not write SQLite. Publication failures retry. Credentials, configuration and raw errors are excluded. The monitor stops with its native server and never replaces sessions, changes grants or requests inference.

Evidence: worker.py settings/initialize_mcp/reconcile_mcp/monitor_mcp; tests/test_mcp_reconciliation.py covers startup settlement, unavailable optional servers, disabled intent, scoped restoration and sanitized transitions. Native harness and blocking-wait fixtures exercise real generated tools. The sibling cointos tests/test_integration.py exercises publication, evaluator spawning/reporting, target waking and messaging through actual native OpenCode. These are scripted-provider checks without GPU or user data.
