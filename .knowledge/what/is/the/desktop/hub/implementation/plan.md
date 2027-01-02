---
status: green
revised_at: "2027-01-02T06:39:16+00:00"
---

Android Hub ships over the owner HTTPS OTA channel. The standalone GTK4 client installs separately via [[how/to/install/the/desktop/hub.md]]. The browser client runs at /dashboard/chat without a desktop installation.

## Android build and publication

The published hub-app/version.json and android/app/build.gradle.kts identify 0.57 (versionCode 60). The manifest describes the downloadable APK, not the version installed on a particular phone. For device verification, compare the build shown in Hub Settings with the published version. Without that device reading, installation on that phone is unverified.

The Kotlin/Compose app targets devices running Android 8 or later. From android/ on halomit, use JDK 21 and SDK 36 to verify the build:

    ANDROID_HOME=$HOME/Android/Sdk ./gradlew --offline testDebugUnitTest assembleDebug lint

[[how/to/publish/the/android/hub/apk.md]] owns version increments, publication and download verification. The shared debug signing key is public, so its signature alone cannot establish provenance. [[how/to/pair/the/android/hub.md]] covers initial installation and Tailscale owner access.

## Updates

Update.kt checks the built-in owner origin independently of the configured chat server. Hub checks on resume and requests periodic network checks at 15-minute intervals, subject to Android scheduling. Settings → Check now starts a manual check.

Only a higher versionCode qualifies. Hub checks the download size and SHA-256 against the manifest and verifies the APK package and build before installation. Android enforces signing compatibility. On Android 12 or later, Settings → Allow Hub updates opens the per-source installation permission. PackageInstaller can update without interaction when Android permits it. Settings → Confirm installation handles the manual path, including older Android versions.

## Desktop next steps

1. Match Android’s four agent pages in the GTK split view. Embed the live Gofer-style transcript first, checking partial output, tool expansion, scrollback and typing wherever input is supported.
2. Close the chat and notification gaps before adding live Working Now and operator controls. Use [[what/is/the/desktop/hub/parity/gap/analysis.md]] as the comparison checklist.
3. Verify native workflows against Android and the local dashboard side by side. Retire the web dashboard only once native parity is demonstrated.
