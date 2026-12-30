# Android Hub 0.32 (build 35)

The dedicated `hub-ota-35` worktree pinned `6a3bc5b74c228d7298a314abcf31680d543742e5`, verified as an ancestor of `origin/main`. Its direct child `b8decb36277fea4696a40ba36987190f284aa7ef` changes only `versionCode` and `versionName` in `android/app/build.gradle.kts`. That child is the APK source.

## Changes since 0.31 (build 34)

Chat is the leftmost page, with a live Transcript page beside it. Readers can fold thoughts and tool results. Transcript decoding runs off the UI thread. The Android changes are `8cb9cde0` and `01c6b456`. This OTA does not deploy server code.

## Verification

The pushed merge `69473fa6cc1cbf438c384c3f77bfd115201aba5e` preserves later notification and dictation commits on `main`. Neither change entered the pinned build.

From `android/`, the clean offline command was `./gradlew --offline clean testDebugUnitTest assembleDebug`. See `build.log` and `build.exit` for the result and `tests.txt` for the XML totals.

OpenJDK 21.0.13.1 passed all 147 tests with zero failures, errors or skips when `HUB_MOTION_FRAMES` pointed at the report's `frames/` directory. The first two clean runs without frame capture each failed `SectionMotionTest.sectionDrag`: the first could not find the composer during drag (line 70), while the second observed unchanged position after release (line 76). See `first-*` and `second-*`. The built-in frame capture path calls `compose.runOnIdle` before drawing. No source or assertion changed. The pass does not establish reliable timing without capture.

`apk.txt` records the debug APK signer for comparison with build 31 (`../hub-ota-publish/endpoint.txt`) and builds 32–34 (`../hub-ota-{32,33,34}/apk.txt`). The certificate SHA-256 across all five builds is `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`.

`bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` publishes the signed debug APK before its manifest (`version.json`). From the worktree root, `python3 .local/reports/hub-ota-35/verify.py` checks the owner HTTPS manifest against the build and compares the download byte for byte (`endpoint.txt`). These checks establish availability, not installation on a phone.

Both HTTPS requests returned 200. The 0.32 (35) manifest matched the 12,129,539-byte build, whose SHA-256 was `28e71961122d279a5dedaa96b2e69098046e70db1c7681171469b512712db50e`. Both the published file and HTTPS download matched the build byte for byte.
