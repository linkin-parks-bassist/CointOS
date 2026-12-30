# Android Hub message field

The unlabelled Material field used 16 dp on every edge. The composer now sets 4 dp on each side and 12 dp above and below the text. This gives a draft 24 dp more width while keeping the first line as tall as the 48 dp Attach and Voice targets. Send remains 52 dp and follows the midpoint of the typing row, excluding any reply quote.

`SectionMotionTest.sendCentresOnGrowingComposer` renders the focused field at 390 × 800 dp on Robolectric API 35 with native graphics at xhdpi. The three `before/` PNGs come from a separate run on 3f4b29e4 (`baseline.log`). The same fixture produced `after/` during the full gate. It checks the one-line and four-line surface heights as well as the control sizes and Send alignment.

From `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/build-frames
mkdir -p "$HUB_MOTION_FRAMES"
d=../.local/reports/composer-padding
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

The baseline used `testDebugUnitTest --tests '*SectionMotionTest.sendCentresOnGrowingComposer'` with the same environment and Gradle flags. At xhdpi, text ink moved left by 24 px in all three pairs. It moved up 4 px on one line and 8 px with four lines, including the attachment case. The 104 px Send button stayed centred: its measured midpoint at x=655 moved from y=72 to 68, 124 to 116 and 172 to 164 respectively. The one-line surface is 48 dp tall instead of 56 dp.

JDK 21 clean gate on Android tree `6c6c15d8d46ff176de9ab284f6e1efc0645d33ce`: exit 0, debug APK assembled, 176 tests passed across 41 suites with zero failures, errors or skips. All 41 XML filenames and contents match `android/app/build/test-results/testDebugUnitTest` byte for byte.
