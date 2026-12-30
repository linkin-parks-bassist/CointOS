# Inline chat timestamps

Native Robolectric, API 35, 360 × 740 dp at xhdpi (2 px/dp). Compare the single-line [before](frames/before/timestamps-single.png) and [after](frames/timestamps-single.png) frames, or the four-line [before](frames/before/timestamps-multi.png) and [after](frames/timestamps-multi.png) frames. Both directions use the same 12 sp clock. The outgoing check stays in the corner.

`BubbleTimestampTest` measured the padded message action node on `ab1a3504` with the same fixture text and measurement code as the clean gate on `638670a4`. The four-line fixtures use explicit breaks to hold line count constant. Coordinates are pixels from the root's top edge.

| Message | Height before → after (px) | Final text / clock baseline before (px) | After (px) |
|---|---:|---:|---:|
| Single incoming | 109 → 81 | 971 / 1000 | 1015 / 1015 |
| Single outgoing | 109 → 81 | 1116 / 1145 | 1132 / 1132 |
| Four incoming | 229 → 201 | 851 / 880 | 895 / 895 |
| Four outgoing | 229 → 201 | 1116 / 1145 | 1132 / 1132 |

Each measured bubble saves 28 px (14 dp). The clock reserves horizontal space, so wide text can wrap sooner, as the unbroken W example shows. That example tests collision avoidance and baseline alignment, not a guaranteed height saving. The receipt test toggles acceptance with clocks both visible and hidden and checks that no other node moves.

## Clean gate from android/

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
d=$PWD/../.local/reports/timestamp-inline
export HUB_MOTION_FRAMES=$d/frames
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

Exit 0: 177 tests in 41 suites, zero failures, errors or skips. `xml/` contains the complete output XML set from `app/build/test-results/testDebugUnitTest/`. Only timestamp frames are archived.
