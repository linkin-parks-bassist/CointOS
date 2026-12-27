---
status: green
revised_at: "2026-12-27T12:17:05+00:00"
---

[[what/is/the/cointos/desktop/hub/design.md]] defines the Android-first target. The native Kotlin/Compose v0.7 (versionCode 7) build in `android/` uses Android 8+ and the Gradle wrapper. From that directory run `ANDROID_HOME=$HOME/Android/Sdk ./gradlew testDebugUnitTest assembleDebug lintDebug` with SDK 36 and JDK 25 on halomit. Debug builds use the public `android/debug.keystore` across machines (signer SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`). Never use this key for releases. If the installed app has a different signer, uninstall it once first (this clears app data). Install `app/build/outputs/apk/debug/app-debug.apk` with `~/Android/Sdk/platform-tools/adb install -r app/build/outputs/apk/debug/app-debug.apk` on an authorized USB device. Connect Tailscale as the configured owner.

Agents opens first with a searchable agent and job tree. Chat supports attachments and reads the tree and latest 100 messages, sends with stable retry IDs and refreshes replies manually. It keeps drafts in memory. The optional chat/overview projection supplies actual and desired phases plus up to eight upcoming timers in the UI. Older hosts show an unavailable notice and retain chat. The GTK4 prototype runs separately with `/usr/bin/python3 -m cointos.hub` against loopback.

Dashboard uses a fixed dark Material 3 palette with tabular numerals. The visible, resumed telemetry panel polls /dashboard/chat/metrics once per second for phase-gated decode and prefill aggregates and separate GPU and RAM readings. Dashboard.kt drives Rates.kt’s LiveRates on Compose display frames. Both traces share 120 seconds, independent 30/250 scale floors and the web display equations in [[how/does/the/dashboard/smooth/live/decode/throughput/in/the/page.md]]. Missing phone samples leave gaps. The aggregate snapshot cannot show scheduler events between polls. Schedules beneath the meters expand in device time.

## Remaining work

1. Verify the v0.7 update over v0.6 on David’s phone, including frame pacing under load, idle decay, gaps and background/resume. Verify Tailscale access, denied users, nested jobs, schedule times, archived targets, reply routing, rotation and lost acknowledgements. Compare with the local dashboard.
2. Implement foreground SSE per [[how/does/the/desktop/hub/chat/work.md]] with cancellation, reconnect, removal, unread position and replacement tests. Extend the shared conversation interface for paging, offline retry and multi-device resume.
3. Exercise large fonts, TalkBack and tablet layouts. Extend narrowly scoped projections for schedule ownership, outcomes and links to the jobs behind activity and health readings.
4. Follow [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] for pairing, Keystore, revocation, encryption and content-free Android notifications before wider rollout. Keep administration local and retain Telegram. New SQLite creation paths require David’s prior approval.
