# Android Hub 0.36 (build 39)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-39` checkout built `0c89e72e830698634c3b741fc6bb0b569614d5dc` from parent `b47842e7d0108fb6f15343b94899410aaecec44b`. The pin still had 36/0.33, so the child changes only the two version fields in `android/app/build.gradle.kts` (`name-status.txt`, `bump.txt`).

Build 39 retains inline media from build 38. Long-pressing a message opens Copy, Reply, Forward and Details. Sent quotes take less space above the message body.

## Verification

`build.log` records the JDK and the `HUB_MOTION_FRAMES` directory set before `./gradlew --offline clean testDebugUnitTest assembleDebug` ran from `android/`. `build.exit` records the exit status.

OpenJDK 21.0.13.1 passed the clean gate on the first run. All 150 tests across 36 suites passed without skips. `MessageMenuTest` covers actions on incoming and outgoing messages, sent quote spacing and forwarding files to a draft. Both `InlineMediaTest` cases passed. `SectionMotionTest.sectionDrag` passed with frame capture (`frames/`), which does not establish timing reliability without capture. `check_tests.py` compared every archived XML name and byte with Gradle's originals before counting cases (`tests.txt`). Run `python3 check_tests.py` here to recount `xml/`.

`apk.txt` records package `org.cointos.hub` and apksigner V2 verification. The certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 38 (`../hub-ota-38/apk.txt`).

The previous HTTPS manifest (`before.txt`) matched the service JSON apart from a trailing newline. From the pinned checkout, `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published the debug APK and `version.json`. `cmp` confirmed the service copy matched the build. Both owner HTTPS routes returned HTTP 200 (`verify.py`, `endpoint.txt`). The manifest reported 39/0.36, and the download matched the build byte for byte: 12,162,307 bytes, SHA-256 `3134849a356fc8249ee9442389e3aaf3f740b75da4be707da6708cde73faf332`.

Merge `dd088fa36784321bd1fd6e302f475bfb645c4dc2` changes only the version fields relative to its first parent. Main retains the later connection banner changes, which are outside the APK pin. Verification covers OTA availability, not installation on a phone. No service restart or ADB was used.
