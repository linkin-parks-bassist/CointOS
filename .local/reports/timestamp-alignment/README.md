# Android Hub timestamp alignment

The clock now occupies its own trailing row immediately below the content, including any document links. Both directions use the same column layout, so a short final line cannot pull the clock up beside the text. The acceptance tick still overlays the trailing inset without affecting measurement.

Native Robolectric captures (API 35, 360 × 740 dp, xhdpi):

- [Single line](frames/timestamps-single.png) shows one line in each direction.
- [Multiple lines](frames/timestamps-multi.png) shows automatic wrapping on the incoming side and an explicit line break on the outgoing side.

Each frame also includes a wide unbroken message. `BubbleTimestampTest` checks the stamp top against the body bottom and the trailing edges against each other. The receipt test compares every other node’s bounds before and after acceptance with timestamps both enabled and disabled.

## Reproduce from android/

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
d=$PWD/../.local/reports/timestamp-alignment
export HUB_MOTION_FRAMES=$d/frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

## Results

Clean JDK 21 gate on `af990543` plus the timestamp change, before the final fetch and rebase: exit 0. The debug APK assembled and all 170 tests passed across 40 suites with zero failures, errors or skips. All 40 XML files match the complete Gradle `app/build/test-results/testDebugUnitTest` XML set byte for byte. Only the two timestamp frames are included here.

| Fixture | Body bottom = stamp top (px) | Shared right edge (px) |
| --- | ---: | ---: |
| Single incoming | 954 | 273 |
| Single outgoing | 1106 | 656 |
| Multi incoming | 906 | 597 |
| Multi outgoing | 1106 | 656 |

In each stamp rectangle the first and last full-colour timestamp pixels were 6 and 23 px below the body bottom respectively.
