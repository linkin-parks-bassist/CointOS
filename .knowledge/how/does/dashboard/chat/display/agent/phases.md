---
status: green
revised_at: "2026-12-30T11:51:57+00:00"
---

The web chat header and roster use GET /dashboard/chat/phases while visible. Each sample gets scheduler execution-summaries in one batch for live managed agents without a committed context hold. The web page requests the next sample four seconds after the previous one finishes because scheduler transitions need not publish chat events. Unavailable scheduler results show unknown. Inactive or external agents retain their roster state.

A matching context_controls record in context_control.HELD takes precedence over the scheduler phase. Both the predecessor and the bound successor show “refreshing context” during the hold. An obsolete record for another execution does not count. Once the continuation is admitted and the hold completes, the scheduler phase applies again. The label describes a delivery hold, not an estimate of time remaining. See [[how/does/proactive/context/rollover/work.md]].

Implementation: cointos/chat.py, context_control.py, service.py and chat.html. The controller test in tests/cointos/test_chat.py covers held and stale records. Run tests/cointos/chat_browser.py with pytest -m '' and Node Playwright for the Chromium header test; CHAT_HEADER selects an optional HTML capture path.
