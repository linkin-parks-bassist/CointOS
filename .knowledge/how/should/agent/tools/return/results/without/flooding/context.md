---
status: green
revised_at: "2026-12-14T07:31:12+00:00"
---

Agent tools return the information needed to decide the next action. Mutations confirm identifiers, durable acceptance/state, delivery or effect; they do not echo supplied instructions, report bodies or configuration snapshots. This is purpose-specific projection, not a generic byte cap.

`list_ephemera` offers caller-selected state, offset and limit. `list_identities` shows contacts. `attachment_status` groups outcomes and identifies failures. `list_backends(budget=true)` shares allowance summaries across models and returns prices. Add `detail=true` for expanded contacts, receipts or per-model usage respectively. [[how/do/agents/create/event/streams.md]] covers directory expansion. `tests/cointos/test_expiry.py` exercises lossless expansion of 2,000 lifecycle rows.

`complete_job` stores and delivers the verified result but returns no MCP content to the completing child. `ephemeral_status` exposes result availability and an explicit selected-transcript read hint; job lists omit result bodies. Telegram mutations return message/chat identifiers and success/error information rather than the sent message. Schedule listings expose timing and control metadata rather than retained instruction text.

Parentage authorizes a parent's child status, result and selected-transcript reads. There is no second provider-policy gate on these already-owned child reads. Persistent and nested parents retain ownership checks; external callers must own the child through their registered parent session. A paused parent does not prevent its existing children from settling through `complete_job`, while ordinary actions remain held.

`read_transcript` and `read_previous_transcript` require exactly one deliberate turn `index` or half-open `span:{start,end}`. Negative indices are supported; `index:-1` means latest. Selection applies to log, text, Markdown, JSON and raw. Missing selection, invalid bounds and spans selecting the entire multi-turn transcript fail. Predecessor unfinished-input receipts contain operational metadata without implicit instruction bodies. A selected turn may still be large; explicit selection is not an output-size guarantee.

Evidence: `cointos/tool_results.py`, `cointos/transcript_cli.py`, `cointos/service.py`, `cointos/mcp.py`; `tests/cointos/test_tool_receipt_semantics.py`, `tests/cointos/test_transcript_selection.py`, and predecessor policy/lifecycle tests.
