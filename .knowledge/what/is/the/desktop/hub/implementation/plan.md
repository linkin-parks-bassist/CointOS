---
status: green
revised_at: "2027-01-02T13:41:58+00:00"
---

CointOS Hub ships from one Compose Multiplatform codebase in `android/`: Android (`:app`) over the owner HTTPS OTA channel, and Linux Desktop (`:desktop`) via `scripts/install-desktop-hub` and `scripts/cointos-hub-desktop` (see [[how/to/install/the/desktop/hub.md]]). The browser client runs at `/dashboard/chat` without installation.

## Android and Desktop build and verification

Read the current OTA version from `/dashboard/chat/app/version` and compare it with `android/app/build.gradle.kts`. [[what/is/the/android/hub/version/ledger.md]] maps build numbers to shipped features. The manifest describes the downloadable APK, not the version installed on a particular phone; device verification requires checking the build shown in Hub Settings.

From `android/` on halomit, use JDK 21 and SDK 36 to verify both Android and Desktop targets:

    ANDROID_HOME=$HOME/Android/Sdk ./gradlew :app:testDebugUnitTest :app:assembleDebug :shared:desktopTest :desktop:compileKotlin :desktop:test

[[how/to/publish/the/android/hub/apk.md]] owns Android version increments, publication and download verification. The shared debug signing key is public, so its signature alone cannot establish provenance. [[how/to/pair/the/android/hub.md]] covers initial pairing and Tailscale owner access.

## Android OTA updates

`Update.kt` checks the built-in owner origin independently of the configured chat server. Hub checks on resume and requests periodic network checks at 15-minute intervals, subject to Android scheduling. Settings → Check now starts a manual check.

Only a higher `versionCode` qualifies. Hub checks the download size and SHA-256 against the manifest and verifies the APK package and build before installation. Android enforces signing compatibility. On Android 12 or later, Settings → Allow Hub updates opens the per-source installation permission.

## Desktop next steps

1. Keep Android and Linux Desktop at feature parity through `:shared` (`commonMain`). See [[what/is/the/desktop/hub/parity/gap/analysis.md]].
2. Package a standalone Linux Desktop distributable (AppImage/Deb) when ready for zero-Gradle startup, and retire the web dashboard only once all operator workflows are verified natively.
