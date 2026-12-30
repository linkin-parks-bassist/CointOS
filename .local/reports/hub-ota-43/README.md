# Android Hub 0.40 (build 43)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-43` checkout built `7ea3c38b816a838585a6572c1a9c445c4c018665` from messenger animation commit `bd1492631b27de533490e3e3bedddb4165228c8f`. Only the version fields changed from 40/0.37 (`name-status.txt`, `bump.txt`). Merge `31e59614386266d42191d8a4500cc3389392e67d` changes only those fields from 42/0.39 relative to its first parent.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` path exported before running `./gradlew --offline clean testDebugUnitTest assembleDebug` from `android/`. `build.exit` records the exit status.

All 156 tests across 38 suites passed on the first run with zero skips, including three `ChatMotionTest` cases and `SectionMotionTest`. The checker compared every archived XML with Gradle's originals by name and bytes (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`. The run captured 26 frames in `frames/`, so it does not establish timing reliability without capture.

`apk.txt` verifies package `org.cointos.hub` and the V2 signature. Certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches the live build 42 APK before publication and `../hub-ota-42/apk.txt`.

The previous owner HTTPS manifest (`before.txt`) matched the service JSON after parsing. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the APK and manifest. `cmp` matched both service files to their local counterparts. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 43/0.40 and the download matched the APK byte for byte: 12,178,691 bytes, SHA-256 `af3516ef0b73f48a2d013631f1f3c4df366c009da9f6741de8aafa453bcda227`.

Verification covers OTA availability without a service restart, ADB or phone operations.
