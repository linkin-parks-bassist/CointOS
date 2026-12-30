# Android Hub 0.35 (build 38)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-38` checkout built `8ad0fe8ab9d84cb8038986e025484c95aa104a9b` from parent `fa24eebf9f04af5bd472d307fbf5c00fd228f76b`. The pin still had 35/0.32 because builds 36 and 37 shipped from separate pins. Only the version fields in `android/app/build.gradle.kts` changed (`name-status.txt`, `bump.txt`).

Compared with build 37, chat shows images and videos above their captions, with inline video controls and a shared Save menu. The pinned APK excludes the later message actions and compact quotes from `b47842e7`.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` directory set before `./gradlew --offline clean testDebugUnitTest assembleDebug` ran from `android/`. `build.exit` records the exit status.

All 147 tests across 35 suites passed on the first run without skips. The two new `InlineMediaTest` cases check layout above captions, viewer and Save actions, document cards and inline video controls using Robolectric metadata. `SectionMotionTest.sectionDrag` passed with frame capture (`frames/`), which does not establish timing reliability without capture. `check_tests.py` compared all archived XML names and bytes to Gradle's originals before counting cases (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`.

`apk.txt` records package `org.cointos.hub` and apksigner V2 verification. The certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 37 (`../hub-ota-37/apk.txt`).

The previous HTTPS manifest (`before.txt`) matched the service manifest before `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the debug APK and `version.json`. `cmp` confirmed the service copy matched the build. From the pinned checkout, `verify.py` checked both owner HTTPS routes (`endpoint.txt`). Both returned HTTP 200. The manifest reported 38/0.35, and the download matched the build byte for byte: 12,129,539 bytes, SHA-256 `579eb7c07e7ca2810fdc42bcfee9089aa60e04af9cd682f0ef01f5f1d9133199`.

Merge `1c28e0e1a4b8d4634d1345b5bc84df9be2aedc50` changes only the two version fields relative to its first parent, preserving later main work. Verification covers OTA availability, not installation or playback on a phone. No service restart or ADB was used.
