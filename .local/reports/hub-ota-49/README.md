# Android Hub 0.46 (build 49)

The dedicated `~/Projects/hub-ota-49` checkout builds
`d210e7069db90a368c15bf73c3b18624563f7586` directly on `origin/main` at
`ab1a35044124aba585b486a7142a643370ef34c2`. Only the version fields changed
from 48/0.45 (`name-status.txt`, `bump.txt`).

## Reproduce the gate

From `android/` with OpenJDK 21 and the Android SDK on the build host:

```bash
export HUB_MOTION_FRAMES="$PWD/../.local/reports/hub-ota-49/frames"
./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest
python3 ../.local/reports/hub-ota-49/check_tests.py app/build/test-results/testDebugUnitTest
```

The checker compares every archived XML filename and byte with the original
Gradle output before counting test cases. Omit the argument to validate only
the archive. Because frame capture was enabled, this run does not establish
timing reliability without it.

OpenJDK 21.0.13.1 completed the clean gate in 1 minute 27 seconds (`build.log`,
`build.exit`: 0). The run captured 61 PNG frames. `tests.txt` records the byte
check for all 41 XML suites: 177 passed, 0 failed, 0 errors, 0 skipped.

## OTA verification

After checking the package and signature (`apk.txt`), I ran
`bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"`
(`publish.log`). Both installed files matched their local counterparts by `cmp`.
`verify.py` checked the owner HTTPS routes (`endpoint.txt`):
`/dashboard/chat/app/version` returned HTTP 200 with 49/0.46, while
`/dashboard/chat/app/download` returned HTTP 200 with the byte-identical
12,195,075-byte APK, SHA-256
`593fc6c89a9fe2b097cad15e4e390e9374e8207c5b603dcaa2a391985edce79f`.

`apksigner` verified V2 on both the build and download with certificate SHA-256
`5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`,
matching OTA 48 (`before.txt`). No ADB or service restart was used.
