# Hub chat timestamps

The clock and optional acceptance check share the final text line when there is at least 8 dp of separation. Otherwise they sit directly below the text. A muted grey (#626565) gives 4.64:1 contrast on sent bubbles and 4.97:1 on received bubbles.

`BubbleTimestampTest` exercises the Conversation screen under Robolectric with native graphics. It checks the final line of a wrapped received message, a sent message with a receipt, the actual clock colour and contrast, and the fallback when the final line is full.

From `android/` with OpenJDK 21:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/build-frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline clean testDebugUnitTest assembleDebug
```

**152 passed across 37 suites**, with zero failures, errors or skips. `build.log` contains the full Gradle output. All suite XMLs from `app/build/test-results/testDebugUnitTest/` are alongside it.

Verified on `61f9d369` after integrating concurrent Android changes. `inline-clock.png` is a crop from the native Robolectric photo reply frame.
