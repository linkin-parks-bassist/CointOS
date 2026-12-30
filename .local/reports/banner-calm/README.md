# Android Hub connection notices

The phone companion now waits **20 seconds** after the first transport failure or HTTP 408/502/503/504. If the outage continues, one compact strip above the current screen reads **Connection down. Retrying…**. Repeated failures do not extend the deadline. The first successful request or stream update dismisses the strip immediately. Automatic retries continue without buttons. The Server settings still offer an explicit connection test.

The screen no longer stacks review-poll, roster, phase, stream, transcript, metrics or send-receipt errors for one outage. The composer keeps an unconfirmed draft and its operation ID so an unchanged retry after recovery is safe. Reconnection does not submit the draft. A rejected request still shows its specific error once, as tested with HTTP 400.

## Why 20 seconds

I measured the last 30 paired `Stopping` → `Started` intervals for `cointos@cointel` through 2026-12-31 01:33:13 +11:00 in the user journal. The median was 3.009 seconds. Two recent intervals were 15.026 and 15.109 seconds. The chat retry loop starts at 500 ms and doubles to a five-second maximum. Twenty seconds allows a roughly 15-second restart plus the next capped retry.

I replayed all 30 measured intervals in parallel against the compiled `Hub.follow` loop on JDK 21 using real elapsed time. The fixture immediately returned HTTP 502 until each interval elapsed, then supplied a chat frame. The median reconnect took **3.516 seconds**. In 29 of 30 runs the link recovered during grace. The 21.268-second gap exposed the strip before recovery at 22.517 seconds. Each run checked that the frame was accepted and cleared the outage. This measures the retry loop with simulated responses, not phone network latency or actual endpoint readiness. See [replay results](replay.csv) and [fixture](Replay.java).

## Verification

Source `a5b875da290d6a0fdeea0a70bd50d31db9761a60`. OpenJDK 21.0.13.1, `HUB_MOTION_FRAMES` set to this report’s `frames` directory. From `android/`, `./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest` exited 0. Across 44 JUnit suites **187 passed, 0 failed, 0 errors, 0 skipped**. SHA-256 comparison verified all 1,549 previously tracked test XMLs were unchanged. The local report also retains `build.log`, `build.exit` and `xml/`.

`OutageScreenTest` captures the production screen while the review poll, chat stream, send and both snapshots fail together. It counts the exact banner in the Compose semantics tree and rejects the old error rows and actions. `ReconnectNoticeTest` covers recovery during grace, late failures after recovery, cancellation, cache hits and non-connectivity errors. `TranscriptScreenTest` checks that retained text stays visible without a second notice.

- [Quiet at 19,999 ms](frames/connection-quiet.png)
- [Single strip at 20,000 ms](frames/connection-down.png)
- [After recovery](frames/connection-recovered.png)

## Changed files

- Android Hub: `AgentPage.kt`, `Approvals.kt`, `Controls.kt`, `Conversation.kt`, `Dashboard.kt`, `Dictation.kt`, `Directory.kt`, `Files.kt`, `Hub.kt`, `Mailbox.kt`, `MainActivity.kt`, `Media.kt`, `MessageMenu.kt`, `ReconnectNotice.kt`, `Update.kt`.
- Tests: `CacheTest.kt`, `ChatAppearanceTest.kt`, `OutageScreenTest.kt`, `ReconnectNoticeTest.kt`, `TranscriptScreenTest.kt`.
- Knowledge: `.knowledge/how/does/android/hub/report/connection/failures.md`, `.knowledge/how/to/pair/the/android/hub.md`.

The replay fixture takes the gap durations in milliseconds as positional arguments. Compile it with JDK 21 and `-proc:none` using the app’s debug unit-test runtime classpath, then run it with that classpath plus the fixture directory. The first column of `replay.csv` contains the 30 input durations.
