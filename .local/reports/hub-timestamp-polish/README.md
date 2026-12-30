# Hub bubble alignment

`before.png` shows the original layout at `6ba8f0de` with the capture hook added. `after.png` uses the same 360 dp native Robolectric fixture. The clock now shares the final text baseline when it fits. The check sits in the trailing corner because it indicates CointOS acceptance, not recipient delivery.

`BubbleTimestampTest` compares the root-relative text baselines within one physical pixel for wrapped incoming and multiline outgoing messages. It also checks the full-line fallback. A separate test adds a receipt with timestamps enabled and disabled, comparing the IDs and exact bounds of all other unmerged semantics nodes before and after each change.

The clean JDK 21 gate passed **159 tests across 39 suites** with no failures, errors or skips. `assembleDebug` succeeded. All suite XML files match the Gradle outputs byte for byte. The incoming clock's bottom ink row moved from y=1015 to y=1013, matching the adjacent text in both frames (grayscale below 140).

The first build daemon exited unexpectedly. An earlier clean run without motion capture failed to locate the composer in SectionMotionTest during a drag. The passing run used the existing motion capture hook, which draws the intermediate frames. No tests were excluded.

From `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
dir=$PWD/../.local/reports/hub-timestamp-polish
export HUB_BUBBLE_FRAME=$dir/after.png
export HUB_MOTION_FRAMES=$PWD/build-frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --no-daemon --max-workers=2 --offline clean testDebugUnitTest assembleDebug > "$dir/build.log" 2>&1
echo $? > "$dir/build.exit"
cp app/build/test-results/testDebugUnitTest/TEST-*.xml "$dir/"
```
