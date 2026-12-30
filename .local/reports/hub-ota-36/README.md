# Android Hub 0.33 (build 36)

The APK was built in `~/Projects/.worktrees/CointOS/hub-ota-36` at `d2bb20c092720380e72eeab75096b47ca8d94af0`. Its parent `85d087af77c960b50aa4de7e4e8a752fc0520c20` still had 34/0.31 because build 35 shipped from a separate pin. Only the two version fields in `android/app/build.gradle.kts` changed (`bump.txt`). Merge `481a798a0196012d09f6e4f4713714df0af0f238` advances main from 35/0.32 to 36/0.33 while preserving later work. The APK excludes later dictation and inline media changes.

Compared with build 35, `41551aaa` selects notification sender avatars by stable agent ID for both the messaging person and large icon. `MessageJobTest.senderIconsFollowStableIdsNotDisplayNames` checks three known IDs and the fallback when display names are misleading.

## Verification

With OpenJDK 21.0.13.1 and `HUB_MOTION_FRAMES` set before launch, `./gradlew --offline clean testDebugUnitTest assembleDebug` ran from `android/` and passed on the first run (`build.log`, `build.exit`). All 148 tests across 34 suites passed without skips, including `SectionMotionTest.sectionDrag`. The six captured frames are in `frames/`. This does not establish timing reliability without capture.

`xml/` contains all original passing suite reports. `check_tests.py` compared file names and bytes against `android/app/build/test-results/testDebugUnitTest` and counted actual test cases (`tests.txt`). Run `python3 check_tests.py` here to recount the archive.

`apk.txt` records package `org.cointos.hub` and apksigner V2 verification. The certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 31 (`../hub-ota-publish/endpoint.txt`) and builds 32–35 (`../hub-ota-{32,33,34,35}/apk.txt`).

The previous HTTPS manifest (`before.txt`) matched the service manifest before `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the signed debug APK and `version.json`. The service copy matched the built APK with `cmp`. From the build checkout, `verify.py` checked both owner HTTPS routes (`endpoint.txt`). Both returned HTTP 200. The 0.33 (36) manifest matched the byte-identical download: 12,129,535 bytes, SHA-256 `035f0b8b7b03a550ed7f79a9119b73e5b39a6627d50d1a3aeb38f27b1c4281e1`.

These checks establish OTA availability, not installation or notification appearance on a phone. No service restart or ADB was used.
