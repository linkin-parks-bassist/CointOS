# Dashboard chat timestamp alignment

The web chat now uses the text baseline rather than a 4px top margin. Metadata follows the last word with a 12px gap or wraps as a unit if it does not fit. The [visual language](../hub-visual-language/README.md) still sets 16px messages and 13px metadata. Delivery ticks belong to the Android client.

| Chromium fixture | Before (`6ba8f0de`) | Live after (SHA-256 below) |
| --- | --- | --- |
| Desktop | [1280](before-1280-13.png) | [1280](after-1280-13.png) |
| Phone | [390](before-390-13.png) | [390](after-390-13.png) |
| Desktop, enlarged metadata | [1280](before-1280-16.png) | [1280](after-1280-16.png) |
| Phone, enlarged metadata | [390](before-390-16.png) | [390](after-390-16.png) |

[Baseline probes](baselines.log) measure the difference in CSS pixels between empty inline blocks at the end of each text run. On this host the default font already aligned. Enlarging only the metadata to 16px exposed a 3px drop with the float. Native alignment gave 0px on every shared line and 24px for a wrapped line in both configurations. Horizontal fit passed at both widths.

The [capture](capture.cjs) hard-reloaded https://halomit.tail4e6fb2.ts.net/dashboard/chat/ with caching disabled and service workers blocked. Both responses matched `cointos/chat.html` byte for byte (SHA-256 `b4b6db341f669013badd3c89736bc2b67b0fdcab94a0b87c74c07862cac199e8`). The browser used synthetic conversation data. No restart was needed.

[Full pytest output](pytest.log): 82 passed plus 8 subtests, 39 warnings. The optional real Qwen4 codec test skipped. Run from the repository root with Node 22, Playwright 1.65.1 on NODE_PATH, CHROMIUM_PATH pointing to headless shell 1252 and the project Python environment active:

```sh
LIVE=1 node .local/reports/hub-chat-timestamp-polish/capture.cjs
python -m pytest -v -m '' tests/cointos/chat_browser.py tests/cointos/test_chat*.py tests/cointos/test_dashboard*.py tests/cointos/test_hub_channel.py tests/scheduler/test_chat_dialects.py
```
