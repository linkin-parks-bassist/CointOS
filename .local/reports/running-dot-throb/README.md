# Android Hub running dot

`StatusDot` renders a 10 dp circle. Only `running` animates: opacity falls from 100% to 55% over 1,200 ms with sine ease-in-out, then reverses for a 2,400 ms cycle. The canvas reads the value at draw time so ticks do not recompose the row. Hub has no separate reduced-motion preference; the transition uses Compose's system motion duration scale.

`RunningDotTest` draws the production composable with native Robolectric graphics (API 35, xhdpi). In `frames/dot-*.png`, the left dot switches from running to idle at the second trough. The centre dot is executing, which shares running's green ink, while the right dot is paused.

From `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
d=$PWD/../.local/reports/running-dot-throb
export HUB_MOTION_FRAMES=$d/frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

The clean JDK 21 gate on `33ebbff8` exited 0 with 47 tasks executed. All 169 tests passed across 40 suites (0 failures, errors or skips). The XML filename set and bytes match `android/app/build/test-results/testDebugUnitTest/*.xml`. The final capture directory was renamed from `frames-final` to `frames` for the archive.

The running centre pixel at (26, 26) over white went from RGB (77, 129, 82) through (118, 158, 122) to (157, 186, 160). It returned to the original green before reaching the same trough again. All frame differences were confined to that dot's 20 × 20 px bounds. After switching to idle, both frames 1,200 ms apart were pixel-identical, with centre RGB (73, 69, 79).
