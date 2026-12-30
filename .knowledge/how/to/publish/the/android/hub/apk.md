---
status: green
revised_at: "2026-12-30T18:53:06+00:00"
---

Bump versionCode and versionName in `android/app/build.gradle.kts` before building for release (pattern: "Bump Android Hub to 0.NN (NN)"); OTA compares versionCode only, so republishing the same code leaves phones on the old build reporting "You have the latest version" (31 Dec 2026: banner-removal shipped as unchanged code 53 and looked dead on-device). The publisher now enforces this: it refuses an APK whose versionCode does not exceed the published manifest's versionCode and names both codes; pass `--force` only for a deliberate republish. Before building, export `ANDROID_HOME="$HOME/Android/Sdk"` (the android directory has no local.properties; without the env var gradle fails with "SDK location not found"). After verifying the build in [[what/is/the/desktop/hub/implementation/plan.md]], run `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` from the repository root. The script extracts version metadata with aapt2 and publishes the APK before the manifest. The live chat route in cointos/chat.py reads the service root's `hub-app/` files, so assembling alone does not publish. No restart is needed.

As part of publishing, record the new versionCode/versionName and what shipped in [[what/is/the/android/hub/version/ledger.md]]; that ledger is the map of what each Hub build on David's phones contains.

Over owner HTTPS, check /dashboard/chat/app/version against the APK's version, byte size and SHA-256. Compare /dashboard/chat/app/download byte-for-byte with android/app/build/outputs/apk/debug/app-debug.apk.

Standing rule (David, 28 Dec 2026, "Yes always be OTA'ing"): every verified Hub build is published OTA-only as a matter of course - no separate approval per build. Verification per this procedure remains required; publication itself needs no ask. A Hub change is not done for David until it is OTA-published and installable on his phone (David, 31 Dec 2026: "Nothing on an app counts as having been done unless it's running on my phone").
