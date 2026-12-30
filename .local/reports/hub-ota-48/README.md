# Android Hub 0.45 (build 48)

The dedicated `~/Projects/hub-ota-48` checkout builds
`a1400b43e9f9b6305e0420980a7e4225237e13c0` directly on `origin/main` at
`d48e378975de650ad7283afdb85dd6169765eb7b`. Only the version fields changed
from 47/0.44 (`name-status.txt`, `bump.txt`).

## Reproduce the gate

From `android/` with OpenJDK 21 and the Android SDK on the build host:

```bash
export HUB_MOTION_FRAMES="$PWD/../.local/reports/hub-ota-48/frames"
./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest
python3 ../.local/reports/hub-ota-48/check_tests.py app/build/test-results/testDebugUnitTest
```

The checker compares every archived XML filename and byte with the original
Gradle output before counting test cases. Omit the argument to validate only
the archive. Because frame capture was enabled, this run does not establish
timing reliability without it.

OpenJDK 21.0.13.1 completed the clean gate in 1 minute (`build.log`,
`build.exit`: 0). The run captured 59 PNG frames. `tests.txt` records the byte
check for all 41 XML suites: 176 passed, 0 failed, 0 errors, 0 skipped.

## OTA verification

After checking the package and signature (`apk.txt`), I ran
`bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"`
(`publish.log`). Both installed files matched their local counterparts by `cmp`.
`verify.py` checked the owner HTTPS routes (`endpoint.txt`):
`/dashboard/chat/app/version` returned HTTP 200 with 48/0.45, while
`/dashboard/chat/app/download` returned HTTP 200 with the byte-identical
12,195,075-byte APK, SHA-256
`ae6d15eb0876550fe9ba6270861b0ecb9fda0d73d2671a3f3113d5173a87a7fe`.

`apksigner` verified V2 on both the build and download with certificate SHA-256
`5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91`,
matching OTA 47 (`before.txt`). No ADB or service restart was used.
