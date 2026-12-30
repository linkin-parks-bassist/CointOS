# Dashboard chat timestamps

The sender and timestamp now share the last line when there is room. The [before](before.png) and [after](after.png) Chromium captures use the same three synthetic messages rendered by `messageRow` at a 1100 px viewport. Each bubble shrank from 78 to 53 CSS pixels. The [390 px example](mobile.png) shows both wrapping and inline placement. These are web fixtures, not native Hub screenshots.

[Tests](test.log): 69 passed plus 8 subtests, including four Chromium cases. The log lists timing advisories and 39 warnings. With Node Playwright on NODE_PATH and the project virtual environment active:

```sh
export PLAYWRIGHT_BROWSERS_PATH=$HOME/.cache/ms-playwright
export CHROMIUM_PATH=$PLAYWRIGHT_BROWSERS_PATH/chromium_headless_shell-1252/chrome-headless-shell-linux64/chrome-headless-shell
python -m pytest -v -m '' tests/cointos/chat_browser.py tests/cointos/test_chat*.py tests/cointos/test_dashboard*.py tests/cointos/test_hub_channel.py
```

Only `cointos/chat.html` was copied into the editable controller checkout. A fresh GET of `/dashboard/chat` matched the tested file byte for byte (SHA-256 `dd94034da0cac21e336a4e454177997030ecf2e2183029ff6069ee0914fc86d7`), so no service restart was needed.
