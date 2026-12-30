# Hub notifications: Android 14

`JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk ./gradlew testDebugUnitTest assembleDebug` from android/ succeeded. The 27 JUnit XML reports contain 111 tests with no failures, errors or skips. MessageJobTest verifies the intent action and per-chat origin and agent paths, blocked-channel handling, multi-chat grouping and history across polls.

On HubOTA34 (read-only, port 5580), the debug APK ran under a separate debug-signed instrumentation APK targeting org.cointos.hub. After clearing app data and granting POST_NOTIFICATIONS on this disposable instance, `am instrument -w fixture.hub/fixture.Fixture` returned RESULT_OK (-1). Fixture.java seeds the old default channel and invokes the real background job body with a synthetic fetch while the launcher is visible. It does not test network latency or live chat. No Hub activity was started.

The screenshot shows the resulting banner. notification.txt extracts the matching record from `dumpsys notification --noredact`; systemui.txt extracts the matching HeadsUp entries from `dumpsys activity service com.android.systemui/.SystemUIService`. Both use the same notification key. The emulator was stopped and `adb kill-server` left no adb process.
