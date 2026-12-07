---
status: green
revised_at: "2026-12-07T01:07:43+00:00"
---

The controller profile registers a trusted importable Python module under `tool_providers`. A managed identity’s `definition.tool_providers` selects its providers for itself and its children. The effective `agent_tools` ceiling filters discovery and invocation. Cwd does not grant a provider. `catalog(config)` returns declarations with `name`, `description`, and an `inputSchema` object; optional `bind(config, station)` supplies bound configuration. Keep both synchronous and free of device I/O. Synchronous `call(bound_config, name, arguments)` runs in a worker thread and returns JSON-compatible data.

The managed `cointos.mcp` bridge preserves provider envelopes with `content` (a list of text or base64 image blocks) and optional boolean `isError`. Use `text` for a text block and `mimeType` plus `data` for an image. Other provider results, malformed envelopes and ordinary core-tool results retain JSON-text serialization. Native delivery of an image is not a guarantee that downstream transcripts omit it.

Evidence: `cointos/service.py`, `cointos/mcp.py`, `tests/cointos/test_provider_content.py`, `tests/cointos/test_capability_audit.py`.
