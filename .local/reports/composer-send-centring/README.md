# Chat composer: Send alignment

The previous bottom alignment and 2 dp inset only centred Send for a 56 dp input. The typing row now exposes its measured midpoint to Compose so Send follows the field as it grows. An attachment belongs to the row, whereas an animated reply quote sits above it.

`before/` uses the capture-only test on 1f72c7b4. The same native Robolectric fixture (API 35, 390 × 800 dp, xhdpi) renders a focused single line, four lines and four lines with an attachment. The gate also checks alignment with a reply open.

The thin red line is Material's focused input indicator. `fieldColors()` uses the theme primary (#9F3B52), which appears just above the outline. The pink strip above the dark composer rule in the supplied crop matches the background gradient: `HubTheme` draws `Site.Glow` (#FFD8D8) over `Site.Canvas` (#FFF9F5) with its centre at 88% of the width on the top edge. The crop does not show a status bar. `MainActivity` requests transparent system bars. Neither visual changed.

From `android/`, run the full gate with:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/build-frames
mkdir -p "$HUB_MOTION_FRAMES"
d=../.local/reports/composer-send-centring
./gradlew --offline --no-daemon --max-workers=2 clean testDebugUnitTest assembleDebug > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

## Results

JDK 21 clean gate exited 0: 166 tests across 39 suites with no failures, errors or skips. `assembleDebug` succeeded. All 39 top-level XML files match the complete Gradle test output set byte for byte. `before/` contains the separate baseline run from 7d5302c9. `after/` contains the gate captures from d154ef3d.

| Frame | Input centre y (px) | Send before | Send after |
| --- | ---: | ---: | ---: |
| Single line | 72 | 72 | 72 |
| Four lines | 144 | 216 | 144 |
| Four lines with attachment | 192 | 312 | 192 |

The rendered button's 104 accent pixels at x=655 gave the same midpoints as the Compose bounds. The single-line frames are pixel-identical. In both taller pairs, all changed pixels fall within the Send column (x=652–755).
