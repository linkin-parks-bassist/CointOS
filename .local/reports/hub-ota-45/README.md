# Android Hub 0.42 (build 45)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-45` checkout pins `4d9ce109d2f6a5177bc867a845086d13c5dcb2e5` directly to scroll fix `4fb05eac499e8feb60825ae426fc26dd6a77717c`. Only the version fields changed from 43/0.40 (`name-status.txt`, `bump.txt`). Merge `670c58b9d6736d4b9039b83bff5c59402555c998` changes 44/0.41 to 45/0.42 on main. The APK excludes later transcript and theme changes.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` path exported before running `./gradlew --offline --no-daemon clean testDebugUnitTest assembleDebug` from `android/`.

`build.exit` records exit status 0. All 163 tests across 39 suites passed on the first run with zero skips. The checker compared every archived XML with Gradle's originals by name and bytes (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`. The run captured 26 frames in `frames/`, so it does not establish timing reliability without capture.

`apk.txt` verifies package `org.cointos.hub` and the V2 signature. Certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches the live build 44 APK before publication (`before.txt`) and the build 45 HTTPS download (`endpoint.txt`).

The previous owner HTTPS manifest matched the service JSON after parsing. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the APK and manifest. `cmp` matched both service files to their local counterparts. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 45/0.42 and the download matched the APK byte for byte: 12,178,691 bytes, SHA-256 `0318cc6b431c57bc694e589e5f4d124416f45bd8b9ce4f18e838b7c79ccc532e`.

Verification covers OTA availability without a service restart, ADB or phone operations.
