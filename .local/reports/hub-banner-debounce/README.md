# Android Hub reconnect banner debounce

`Hub.follow` still reconnects immediately and keeps the existing 500 ms → 5 s capped retry schedule, but a reconnect now warns in the chat only after the stream has stayed down for `RECONNECT_BANNER_DELAY_MS` (3,000 ms). A brief drop that recovers on the first retry produces no pink stale-messages banner. An ongoing outage shows the banner after three seconds, and a successful chat frame clears it.

`ReconnectNotice.kt` owns the immediate error text used by the empty-conversation placeholder plus the delayed banner text. Repeated failures during the delay update the pending error without restarting the timer; failures after the banner is visible update its message. A missing conversation (HTTP 404) still warns immediately because it will not reconnect. `Hub.kt` wires the notice into `select`, `receive`, and `follow`; `Conversation.kt` renders the banner from `threadBanner` and leaves the placeholder on `threadError`.

## Verification

Run in this worktree on halomit, 2026-12-30, with `ANDROID_HOME=~/Android/Sdk`:

- `./gradlew testDebugUnitTest --console=plain` — **BUILD SUCCESSFUL**, 29 suites, 122 tests, 0 failures/errors/skipped (`unit-tests.log`, `test-summary.txt`).
- `ReconnectNoticeTest` — 9 tests covering brief recovery with no banner, persistent outage banner after 3 s, retry failures retaining the timer, immediate 404 warning, reset cancellation, and Hub.follow end-to-end with an injected live stream (`ReconnectNoticeTest.xml`). The Hub integration tests assert the first retry still happens at 500 ms and the banner appears only after 3,000 ms.
- `./gradlew assembleDebug --console=plain` — **BUILD SUCCESSFUL** (`assemble-debug.log`); APK SHA-256 in `apk-sha256.txt`.

No adb or emulator was used; evidence is JVM unit tests and the debug assembly.
