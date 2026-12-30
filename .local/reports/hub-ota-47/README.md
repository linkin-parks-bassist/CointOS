# Android Hub 0.44 (build 47)

The dedicated `~/Projects/.worktrees/CointOS/hub-ota-47` checkout builds
`bbfeb8df9b26e33adf8bd23803bee22136c056ba` directly on
`3ef7bcd32c1d01f72f1ed981c45a6cf6122a6cad`. Only the version fields changed
from 46/0.43 (`name-status.txt`, `bump.txt`). This base includes the tab
latency changes through `823ff16c` plus the composer indicator and padding changes.

## Reproduce the gate

From `android/` with OpenJDK 21 and the Android SDK on the build host:

```bash
export HUB_MOTION_FRAMES="$PWD/../.local/reports/hub-ota-47/frames"
./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest
python3 ../.local/reports/hub-ota-47/check_tests.py app/build/test-results/testDebugUnitTest
```

The checker compares XML filenames and bytes before counting individual test
cases. Without the argument it checks the archived suites alone. Because frame
capture was enabled, the gate does not measure timing reliability without it.

OpenJDK 21.0.13.1 completed the clean gate in 48s (`build.log`,
`build.exit`: 0). The run captured 59 frames. `tests.txt` records the byte check:
41 XML suites: 176 passed, 0 failed, 0 errors, 0 skipped.

## OTA verification

After checking the package and signature (`apk.txt`), I ran
`bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"`
(`publish.log`). Both installed files matched their local counterparts by `cmp`.
`verify.py` checked the owner HTTPS routes (`endpoint.txt`):
`/dashboard/chat/app/version` returned HTTP 200 with 47/0.44, while
`/dashboard/chat/app/download` returned HTTP 200 with the byte-identical
12,195,075-byte APK, SHA-256
`cdc2a128c5b5424788740f47175a004ed0b40559b9b6cf19d2dc80510f78a625`.

`apksigner` verified V2 on both the build and download with certificate SHA-256
`5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`,
matching OTA 46 (`before.txt`). No ADB or service restart was used.
