# Android Hub 0.38 (build 41)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-41` checkout built `89e91df93b506078199af2b3a45dfa6e0f94daa3` from `06c3b8b1e477743dbe3c54eb9e44326616b2967d`. Only the version fields changed from 39/0.36 (`name-status.txt`, `bump.txt`). Bubble timestamps share the last message line when space permits. Later main changes are outside this APK.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` path exported before running `./gradlew --offline clean testDebugUnitTest assembleDebug` from `android/`. `build.exit` records the exit status. Run `python3 check_tests.py` here to recount the archived JUnit results in `xml/`.

All 152 tests across 37 suites passed on the first run without skips, including `BubbleTimestampTest.timeSharesTheFinalLineWhenItFitsIncludingTheReceipt`. The checker matched every XML name and byte against Gradle's originals (`tests.txt`). `SectionMotionTest` ran with frame capture (`frames/`), so this result does not establish timing reliability without capture.

`apk.txt` confirms package `org.cointos.hub` and V2 signature verification. The certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 40 (`../hub-ota-40/apk.txt`).

The previous owner HTTPS manifest (`before.txt`) matched the service JSON. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the APK and manifest. `cmp` matched both service files to their local counterparts. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 41/0.38 and the download matched the build byte for byte: 12,162,307 bytes, SHA-256 `c12b1fb5986ccbf69ee2326a7f8080f53d9f601120ef8ea3da1c69c2eee70cb5`.

Merge `f61586130b4656d50b45e7fb89041bcd2eec66c0` changes only the version fields relative to its first parent. Verification covers OTA availability without a service restart, ADB or phone operations.
