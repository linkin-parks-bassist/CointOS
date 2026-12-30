# Android Hub 0.43 (build 46)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-46` checkout builds
`821cade037458a8851f832738d2e59656247f0e0` directly on
`2def85c8e74466a4eb60c8c16bb6ba8f19e8acc1`. Only the version fields changed
from 45/0.42 (`name-status.txt`, `bump.txt`). This base includes the menu
rework, transcript tab polish, website theme tokens and calendar hint removal.

## Reproduce the gate

From `android/` with OpenJDK 21 and the Android SDK on the build host:

```bash
export HUB_MOTION_FRAMES="$PWD/../.local/reports/hub-ota-46/frames"
./gradlew --offline --no-daemon clean testDebugUnitTest assembleDebug
python3 ../.local/reports/hub-ota-46/check_tests.py app/build/test-results/testDebugUnitTest
```

The checker compares XML filenames and bytes before counting individual test
cases. Without the argument it checks the archived suites alone. Frame capture
was enabled, so this run does not measure timing reliability without capture.

OpenJDK 21.0.13.1 completed the clean gate in 46 seconds (`build.log`,
`build.exit`: 0). All 165 tests passed across 39 byte-checked XML suites
with zero failures, errors or skips (`tests.txt`). The run captured 29 frames.

## OTA verification

After checking the package and signature (`apk.txt`), I ran
`bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"`.
Both installed files matched their local counterparts by `cmp`.
`verify.py` checked the owner HTTPS routes (`endpoint.txt`):
`/dashboard/chat/app/version` returned HTTP 200 with 46/0.43, while
`/dashboard/chat/app/download` returned HTTP 200 with the byte-identical
12,195,075-byte APK, SHA-256
`d77c761231c884ac425c0f2f808928c659f21f49661e167b9b9af3ceaf48dac6`.

`apksigner` verified V2 on both the build and download with certificate SHA-256
`5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`,
matching OTA 45 (`before.txt`). No ADB or service restart was used.
