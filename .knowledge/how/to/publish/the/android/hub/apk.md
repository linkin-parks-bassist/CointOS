---
status: green
revised_at: "2026-12-28T06:21:37+00:00"
---

After verifying the build in [[what/is/the/desktop/hub/implementation/plan.md]], run `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` from the repository root. The script extracts version metadata with aapt2 and publishes the APK before the manifest. The live chat route in cointos/chat.py reads the service root's `hub-app/` files, so assembling alone does not publish. No restart is needed.

Over owner HTTPS, check /dashboard/chat/app/version against the APK's version, byte size and SHA-256. Compare /dashboard/chat/app/download byte-for-byte with android/app/build/outputs/apk/debug/app-debug.apk.

Standing rule (David, 28 Dec 2026, "Yes always be OTA'ing"): every verified Hub build is published OTA-only as a matter of course - no separate approval per build. Verification per this procedure remains required; publication itself needs no ask.
