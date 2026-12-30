# Android Hub 0.34 (build 37)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-37` checkout built `e7f52c4bf860be7a925624ca1bda154002924bbe` from parent `3bbc581911dc19a9608301a168ddb4e4d4dc1615`. The pin still had 34/0.31 because builds 35 and 36 shipped from separate pins. Only the version fields in `android/app/build.gradle.kts` changed (`bump.txt`).

Compared with build 36, the voice hold gesture sends on release unless the user slides up to discard. Blank speech stays silent. The pinned APK excludes later inline media and message menu changes on main.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` directory set before `./gradlew --offline clean testDebugUnitTest assembleDebug` ran from `android/`. `build.exit` records its exit status.

The first run passed all 145 tests across 34 suites without skips. The pin replaces five earlier voice gesture tests with two new cases, accounting for the difference from build 36. `VoiceHoldTest` checks a single send on release, irreversible slide-up discard and recovery after blank speech. `SectionMotionTest.sectionDrag` passed with frame capture (`frames/`), which does not establish reliability without capture. `check_tests.py` compared all XML names and bytes to Gradle's `android/app/build/test-results/testDebugUnitTest` originals before counting the cases (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`.

`apk.txt` shows `org.cointos.hub` and apksigner V2 verification. The signer SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 31 (`../hub-ota-publish/endpoint.txt`) and builds 32–36 (`../hub-ota-{32,33,34,35,36}/apk.txt`).

The previous HTTPS manifest (`before.txt`) matched the service manifest before `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the debug APK and `version.json`. `cmp` confirmed the service copy matched the build. From the pinned checkout, `verify.py` checked both owner HTTPS routes (`endpoint.txt`). Both returned HTTP 200. The manifest reported 37/0.34, and the download matched the build byte for byte: 12,129,539 bytes, SHA-256 `93469853c5d328763b52f9fdc995da13b70c65c4c77021f1489475421d718211`.

The merge of `e7f52c4b` into main changes only the two version fields relative to its first parent, preserving later work. Verification covers OTA availability, not installation or microphone behavior on a phone. No restart or ADB was used.
