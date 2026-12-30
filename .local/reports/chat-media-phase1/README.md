# Hub chat media, phase 1

A managed worker can call `send_message(to="mailbox:dashboard-chat", id="plot-1", text="Results", attachments=[{"path":"/granted/plot.png"}])`. Omit `text` for a file-only send. Retry with the same ID only for the same submission. Hub messages use the dashboard mailbox, not `user.messages`. Local station imports use the effective filesystem grants. Remote scheduler paths are not opened on the controller.

## HTTP and storage

`test_chat_media_curl_worker` launches a synthetic worker with the normal controller HTTP handler and fake scheduler. Four concurrent curl POSTs returned one event. After deletion of the source, retry returned the same receipt. Curl retrieved the history and original through the authorized dashboard. `receipt.json`, `history.json`, `curl.log` and `hub.png` capture this exchange. The 11,486 served bytes matched `cointos/chat-512.png` exactly. Expiry removed the original and GET returned 404. No live user or external sink participated.

`tests.log` covers both directions with PNG and PDF, grant boundaries, quotas, rollback, startup reconciliation, successor continuity, expiry, legacy references, Chromium and the paired encrypted upload/download path. The selected run includes slow tests, so the repository's quick-only timing warnings are informational. Reproduce from the repository root with Node 22, Playwright and Chromium available:

```sh
python -m pytest -m '' -q tests/cointos/{test_chat,test_chat_files,test_hub_channel,chat_browser,test_expiry,test_retention,test_mcp_refresh,test_telegram_replies,test_tool_catalog_lifecycle}.py
COINTOS_MEDIA_EVIDENCE=.local/reports/chat-media-phase1 python -m pytest -m slow -s tests/cointos/test_chat.py -k chat_media_curl_worker
```

## Android

From `android/`, `JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ./gradlew testDebugUnitTest assembleDebug` exercises native bitmap pixels, digest verification, cache limits and malformed inputs. See `gradle.log` and `android-tests.txt`.

`build.sh` packages the actual curl history and downloaded original into an isolated application ID. `MediaActivity.kt` seeds the verified file cache before passing parsed history to the production `Conversation`. The read-only HubOTA34 render checks the offline UI, not a live Tailscale connection. `render.sh` checks for competing emulators and stops adb on exit. Run it only after the fixture build. `inline.png` shows the embedded image with caption and original file action. Its 412 × 412 interior matched the corresponding source pixels exactly. Tapping its accessibility bounds opened `fullscreen.png` with Open and Save. The emulator used port 5584. The adb shutdown check was empty at teardown.
