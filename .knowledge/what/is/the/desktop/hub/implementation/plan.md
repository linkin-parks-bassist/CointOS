---
status: green
revised_at: "2026-12-27T11:54:44+00:00"
---

[[what/is/the/cointos/desktop/hub/design.md]] defines the Android-first target. The native Kotlin/Compose preview in `android/` uses Android 8+ and the Gradle wrapper. From that directory run `ANDROID_HOME=$HOME/Android/Sdk ./gradlew assembleDebug testDebugUnitTest` with SDK 36 and JDK 25 on halomit. Debug builds use the public `android/debug.keystore` across machines. Never use this key for releases. If the installed app has a different signer, uninstall it once first (this clears app data). Install `app/build/outputs/apk/debug/app-debug.apk` with `~/Android/Sdk/platform-tools/adb install -r app/build/outputs/apk/debug/app-debug.apk` on an authorized USB device. Connect Tailscale as the configured owner.

The phone reads the tree and latest 100 messages, sends with stable retry IDs and refreshes replies manually. It keeps drafts in memory. The optional chat/overview projection supplies actual and desired phases plus up to eight upcoming timers in the UI. Older hosts show an unavailable notice and retain chat. The GTK4 prototype runs separately with `/usr/bin/python3 -m cointos.hub` against loopback.

## Remaining work

1. At an authorized deployment, activate the read-only projection and check the installed app on David’s phone. Verify Tailscale access, denied users, nested jobs, schedule times, archived targets, reply routing, rotation and lost acknowledgements. Compare with the local dashboard.
2. Implement foreground SSE per [[how/does/the/desktop/hub/chat/work.md]] with cancellation, reconnect, removal, unread position and replacement tests. Extend the shared conversation interface for paging, offline retry and multi-device resume.
3. Add activity and health graphs, schedule ownership and outcomes through narrowly scoped projections. Exercise large fonts, TalkBack and tablet layouts.
4. Follow [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] for pairing, Keystore, revocation, encryption and content-free Android notifications before wider rollout. Keep administration local and retain Telegram. New SQLite creation paths require David’s prior approval.
