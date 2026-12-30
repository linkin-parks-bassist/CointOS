# Android Hub 0.41 (build 44)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-44` checkout built `71b401dc357a47e8f903841beb111c497f31dfb0` from bubble timestamp polish revision `f7c78f505b468f746ec1d6897c4083c74ab4be1e`. Only the version fields changed from 43/0.40 (`name-status.txt`, `bump.txt`). Merge `ec9725691639de9016e28d1b568a0977e156719e` applies the same diff to its first parent. The later scroll changes on main are outside this APK.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` path exported before running `./gradlew --offline --no-daemon clean testDebugUnitTest assembleDebug` from `android/`. `build.exit` records exit status 0.

All 159 tests across 39 suites passed on the first run with zero skips. The checker compared every archived XML with Gradle's originals by name and bytes (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`. The run captured 26 frames in `frames/`, so it does not establish timing reliability without capture.

`apk.txt` verifies package `org.cointos.hub` and the V2 signature. Certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches the live build 43 APK before publication (`before.txt`) and the build 44 HTTPS download (`endpoint.txt`).

The previous owner HTTPS manifest matched the service JSON after parsing. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the APK and manifest. `cmp` matched both service files to their local counterparts. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 44/0.41 and the download matched the APK byte for byte: 12,178,691 bytes, SHA-256 `17e83d1e8d2ebab93ff782a188a6e356fa75fbd3b23696a31c357ff79d51a02f`.

Verification covers OTA availability without a service restart, ADB or phone operations.
