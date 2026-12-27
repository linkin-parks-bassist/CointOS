---
status: green
revised_at: "2026-12-27T10:23:28+00:00"
---

[[what/is/the/cointos/desktop/hub/design.md]] defines the target. [[how/does/the/desktop/hub/map/cointos/features.md]] tracks service coverage.

**Phase 1 baseline.** From the repository run `/usr/bin/python3 -m cointos.hub` with system PyGObject and GTK4. The optional client uses the standard library and fixed http://127.0.0.1:4222 dashboard routes. It shows GPU busy, actual/desired identity phases, backends and eight upcoming entries with known times. The indented agent/job list opens a message window with a single-line composer. Enter sends. Refresh updates replies manually. Drafts and uncertain retry IDs live only until exit. The scaffold requires local dashboard controls for chat. It creates no database and needs no daemon change. Run `.venv/bin/python -m pytest -q tests/cointos/test_hub.py` for projection and retry checks.

## Remaining work in order

2. **Live conversation.** Implement [[how/does/the/desktop/hub/chat/work.md]] SSE and multiline editing first. Use a cancellable reader for the selected address and dispatch UI updates on GTK's main context. Exercise delayed replies, lost acknowledgements, removal, replacement, reconnect, held jobs and rapid switching with synthetic traffic. Verify zero idle snapshot polling and no duplicate sends.
3. **Dashboard parity.** Add the activity graph, inspector, actions and profile login. Coalesce pushed state/activity events with one fresh snapshot in flight and defer hidden updates. Test degraded scheduler data, read-only mode, confirmations, contradictory observations and reconnect across service restart. Compare each panel and command with the web client.
4. **Knowledge and automation.** Connect authorized KT reads, breadcrumbs and search. Add station, backend, event, delivery and schedule editors through separately authorized service access. Validate a timer → job → chat → receipt journey, denied roots and cross-provider boundaries. Keep scheduler execution authority behind CointOS.
5. **Release.** Add desktop entry and optional packaging, refine assistive labels and shortcuts, verify keyboard-only operation, high contrast, large text, narrow layouts and low idle CPU. Keep web clients available. Coordinate shared history and remote pairing with the phone plan.

Use existing service storage. Any new SQLite creation path requires David's prior approval covering purpose, writes and retention.
