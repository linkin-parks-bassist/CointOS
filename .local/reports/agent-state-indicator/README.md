# Dashboard chat activity

The conversation header and the agent list show the scheduler's current phase, including running, idle, queued and waiting. An amber **refreshing context** label overrides the scheduler during a committed handoff, including the save turn and successor binding. It ends when CointOS admits the continuation. It indicates a delivery hold, not a countdown. A paused identity keeps its roster label. Missing scheduler data shows unknown.

The visible web page samples `/dashboard/chat/phases` again four seconds after each response because a phase change need not generate a chat event. A brief phase can fall between samples. The label does not infer a handoff from silence, native compaction or a past lifecycle event. This change is for web chat, not the Android client.

## Verification

* [Chromium header capture](headers.html) contains the three rendered fixture headers. The browser test supplies phase responses while the chat stays open. The independent HTTP test uses controller storage and a synthetic scheduler to exercise a refresh request, both sides of binding, completion, a stale hold, pause and scheduler failure.
* [Relevant gate](gate.log): 98 tests and 10 subtests passed, including all four Chromium tests. Run `.venv/bin/python -m pytest -v -m '' tests/cointos/chat_browser.py tests/cointos/test_chat*.py tests/cointos/test_dashboard*.py tests/cointos/test_context_control.py tests/cointos/test_context_rollover.py tests/scheduler/test_execution_status.py` with Node Playwright and Chromium. Set `CHAT_HEADER` to capture the fixture HTML.
* [Default timing gate for the new controller test, context and scheduler status suites](strict.log): 34 tests and 2 subtests passed. The initial [combined run](focused.log) incorrectly applied the quick-only 100 ms budget to browser tests, so the relevant gate above explicitly includes slow tests.
* [Repository quick suite](quick.log): 1,536 tests and 159 subtests passed with 3 skips, but the command failed its 100 ms timing check on other tests. [Rerun with COINTOS_QUICK_LIMIT=1](quick-1s.log) passed with the same counts. This is not a pass under the default full-suite timing budget. Each log has a corresponding `.exit` file.
