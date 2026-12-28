---
status: green
revised_at: "2026-12-28T03:25:09+00:00"
---

[[what/is/the/cointos/desktop/hub/design.md]] defines the Android-first target. The native Kotlin/Compose v0.11 (versionCode 14) build in `android/` uses Android 8+ and the Gradle wrapper. From that directory run `ANDROID_HOME=$HOME/Android/Sdk ./gradlew testDebugUnitTest assembleDebug lintDebug` with SDK 36 and JDK 21 on halomit. Debug builds use the public `android/debug.keystore` across machines (signer SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`). Never use this key for releases. If the installed app has a different signer, uninstall it once first (this clears app data). Install `app/build/outputs/apk/debug/app-debug.apk` with `~/Android/Sdk/platform-tools/adb install -r app/build/outputs/apk/debug/app-debug.apk` on an authorized USB device. Connect Tailscale as the configured owner.

Home opens first and connects automatically via [[how/to/pair/the/android/hub.md]]. See [[what/is/the/cointos/desktop/hub/design.md]] for navigation and [[how/does/the/desktop/hub/chat/work.md]] for live messaging. The GTK4 prototype runs separately with `/usr/bin/python3 -m cointos.hub` against loopback.

For OTA publication see [[how/to/publish/the/android/hub/apk.md]]. Builds 12 and 13 can self-update to build 14. Earlier builds require the old installer flow or an owner download. On Android 12+ first launch opens Install unknown apps for CointOS Hub. Enable Allow from this source once. Settings → Allow Hub updates reopens that screen. JobScheduler checks on resume and periodically (15-minute requested interval, subject to Android scheduling and network access). It uses the built-in owner HTTPS origin even if chat points elsewhere because the shared debug signer is public. The APK must match the newer manifest’s size, SHA-256, package and build. Android verifies the signature. PackageInstaller handles self-update with USER_ACTION_NOT_REQUIRED and UPDATE_PACKAGES_WITHOUT_USER_ACTION. Android may still require confirmation. On a veto or Android 8–11, use Settings → Confirm installation. Settings also shows status and Check now.

Both plots share one resumed scheduler push feed. Rates.kt advances the 1.2 s EMA at input transitions and on display frames. It preserves history for 120 seconds and renders one stable vertex per 100 ms interval plus all transitions and the live tip. Idle input is zero. The adaptive 0.7 s scale targets 115% of the visible peak with 30/250 floors. ChartTimingTest measures host raster cost, not phone FPS.

## Remaining work

1. Verify the build 14 installation over builds 11–13 on David’s phone, including frame pacing under load, idle decay, gaps and background/resume. Verify Tailscale access, denied users, nested jobs, schedule times, archived targets, reply routing, rotation and lost acknowledgements. Compare with the local dashboard. Test silent self-update and Android's confirmation fallback with a higher-code, matching-signer APK, including interrupted downloads, permission settings, cancellation and successful installation.
2. Extend the shared conversation interface for paging, offline retry and multi-device resume. Verify operator settings and reconnects on-device.
3. Exercise large fonts, TalkBack and tablet layouts. Extend narrowly scoped projections for schedule outcomes and links to the jobs behind activity and health readings.
4. Follow [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] for independent channel review, multi-device access and content-free notifications before wider rollout. Keep general administration local and retain Telegram. New SQLite creation paths require David’s prior approval.
