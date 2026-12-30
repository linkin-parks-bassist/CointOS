# Dashboard chat activity

The conversation header and the agent list show the scheduler's current phase, including running, idle, queued and waiting. An amber **refreshing context** label overrides the scheduler during a committed handoff, including the save turn and successor binding. It ends when CointOS admits the continuation. It indicates a delivery hold, not a countdown. A paused identity keeps its roster label. Missing scheduler data shows unknown.

The visible web page samples `/dashboard/chat/phases` again four seconds after each response because a phase change need not generate a chat event. A brief phase can fall between samples. The label does not infer a handoff from silence, native compaction or a past lifecycle event. This change is for web chat, not the Android client.

## Verification

* [Chromium header capture](headers.html) contains the three rendered fixture headers. The browser test supplies phase responses while the chat stays open. The independent HTTP test uses controller storage and a synthetic scheduler to exercise a refresh request, both sides of binding, completion, a stale hold, pause and scheduler failure.
* [Relevant gate](gate.log): 98 tests and 10 subtests passed, including all four Chromium tests. Run `.venv/bin/python -m pytest -v -m '' tests/cointos/chat_browser.py tests/cointos/test_chat*.py tests/cointos/test_dashboard*.py tests/cointos/test_context_control.py tests/cointos/test_context_rollover.py tests/scheduler/test_execution_status.py` with Node Playwright and Chromium. Set `CHAT_HEADER` to capture the fixture HTML.
* [Default timing gate for the new controller test, context and scheduler status suites](strict.log): 34 tests and 2 subtests passed. The initial [combined run](focused.log) incorrectly applied the quick-only 100 ms budget to browser tests, so the relevant gate above explicitly includes slow tests.
* [Repository quick suite](quick.log): 1,536 tests and 159 subtests passed with 3 skips, but the command failed its 100 ms timing check on other tests. [Rerun with COINTOS_QUICK_LIMIT=1](quick-1s.log) passed with the same counts. This is not a pass under the default full-suite timing budget. Each log has a corresponding `.exit` file.

## Live verification

After deploying the four controller files from `d509017c` and running `cointos restart cointos`, `/health` and `/dashboard/chat` returned HTTP 200. The live HTML matched the checkout (SHA-256 `eaaebc015be136922dadeb8acc78379d06253fae078a32d2d9f5f9a667d28cf2`). Headless Chromium saw “refreshing context” in both the header and roster for Cointelamateur during a natural handoff. A separate browser load after the transition showed “running” in both places. No test message or refresh was sent to the live agent.

Four-second samples of the matching controller record and live phase endpoint on 30 December 2026 (AEDT):

| Time | Control | Web phase | Healthy runtime push revision |
|---|---|---|---|
| 22:53:35 | draining | refreshing_context | 16723886 |
| 22:54:03 | requested | refreshing_context | 16723894 |
| 22:54:07 | open | running | 16723998 |

The samples did not catch the short binding step. The controller fixture covers that step.
