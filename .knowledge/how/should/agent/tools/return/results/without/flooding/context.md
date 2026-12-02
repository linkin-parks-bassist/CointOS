---
status: green
revised_at: "2026-12-02T06:15:31+00:00"
---

Agent tools return the information needed to decide the next action. Mutations confirm identifiers, durable acceptance/state, delivery or effect; they do not echo supplied instructions, report bodies or configuration snapshots. This is purpose-specific projection, not a generic byte cap.

`complete_job` stores and delivers the verified result but returns no MCP content to the completing child. `ephemeral_status` exposes result availability and an explicit selected-transcript read hint; job lists omit result bodies. Telegram mutations return message/chat identifiers and success/error information rather than the sent message. Schedule listings expose timing and control metadata rather than retained instruction text.

`read_transcript` and `read_previous_transcript` require exactly one deliberate turn `index` or half-open `span:{start,end}`. Negative indices are supported; `index:-1` means latest. Selection applies to log, text, Markdown, JSON and raw. Missing selection, invalid bounds and spans selecting the entire multi-turn transcript fail. Predecessor unfinished-input receipts contain operational metadata without implicit instruction bodies. A selected turn may still be large; explicit selection is not an output-size guarantee.

Evidence: `cointos/tool_results.py`, `cointos/transcript_cli.py`, `cointos/service.py`, `cointos/mcp.py`; `tests/cointos/test_tool_receipt_semantics.py`, `tests/cointos/test_transcript_selection.py`, and predecessor policy/lifecycle tests.
