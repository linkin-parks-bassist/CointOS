# Android Hub 0.39 (build 42)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-42` checkout built `1e59496a4571d0a251264f43ceb99d97d90c422c` from `9e23a2ee680c7adc27644e52b230f53285f71004` for the inline image preview and message menu changes. Only the version fields changed from 40/0.37 (`name-status.txt`, `bump.txt`). Merge `35fc61d02ab925848dc814601883c117b8611698` changes only those fields from 41/0.38 relative to its first parent. Later main changes are outside this APK.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` path exported before running `./gradlew --offline clean testDebugUnitTest assembleDebug` from `android/`. `build.exit` records the exit status.

All 154 tests across 37 suites passed on the first run with zero skips, including the inline detail and shared Save menu tests in `InlineMediaTest`. The checker compared every archived XML with Gradle's originals by name and bytes (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`. `SectionMotionTest` ran with capture enabled (`frames/`), so this run does not establish timing reliability without capture.

`apk.txt` verifies package `org.cointos.hub` and the V2 signature. Certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches both the live build 41 APK before publication and `../hub-ota-41/apk.txt`.

The previous owner HTTPS manifest (`before.txt`) matched the service JSON after parsing. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the APK and manifest. `cmp` matched both service files to their local counterparts. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 42/0.39 and the download matched the APK byte for byte: 12,162,307 bytes, SHA-256 `b11e931c47a27de6f76142d0be064d7d352a8b07a1cc44b0ee4e0042768f9a47`.

Verification covers OTA availability without a service restart, ADB or phone operations.
