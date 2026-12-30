# Android Hub 0.37 (build 40)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-40` checkout built `e6baf00570e091ba08ae2e672470ea556a567189` from `c873ecf6638364fa2db7a35ade1795868617dc89`. The pin had 38/0.35, so only the two version fields changed (`name-status.txt`, `bump.txt`).

Brief connection failures stay quiet. If a failure persists, the banner appears above the retained content and fades in place after recovery. The later bubble timestamp changes remain on main outside this APK.

## Verification

`build.log` records OpenJDK 21.0.13.1 and the `HUB_MOTION_FRAMES` path exported before running `./gradlew --offline clean testDebugUnitTest assembleDebug` from `android/`. `build.exit` records the exit status. Run `python3 check_tests.py` here to recount the archived JUnit results in `xml/`.

All 151 tests across 36 suites passed on the first run without skips, including `TranscriptScreenTest.transcriptFlapsStayQuietButSustainedFailureFadesAfterRecovery`. The checker matched every XML name and byte against Gradle's originals (`tests.txt`). `SectionMotionTest` ran with frame capture (`frames/`), so this result does not establish timing reliability without capture.

`apk.txt` confirms package `org.cointos.hub` and V2 signature verification. The certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 39 (`../hub-ota-39/apk.txt`).

The previous owner HTTPS manifest (`before.txt`) matched the service JSON. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the APK and manifest. `cmp` matched both service files to their local counterparts. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 40/0.37 and the download matched the build byte for byte: 12,162,307 bytes, SHA-256 `eaeac7ebc4b3dd789b150dd072f7bc6661ed350def2971c89901322b8440556a`.

Merge `4bdeab59865def75d58eaf2f86bf8733d8cb28e0` changes only the version fields relative to its first parent. Verification covers OTA availability without a service restart, ADB or phone operations.
