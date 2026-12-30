# Android Hub chat motion

**156 tests passed in 38 suites, with zero failures, errors or skips.** OpenJDK 21.0.13.1 ran all 47 Gradle tasks. `build.log` is the full output. All 38 files in `xml/` matched the generated XMLs byte for byte. All 26 PNGs in `frames/` decoded successfully.

At `4cb8be23`, agent sections already tracked swipes and settled in 150–210 ms. Reply dragging and the reconnect banner also animated. The long-press menu used Material’s default popup transition. Neither sent nor received messages had an entrance. The spinner replaced the send icon immediately, while Jump and top-level navigation cut to their destinations.

`ChatMotionTest` pauses Compose’s clock to check:

- `frames/send-*` and `frames/receive-*`: live echoes rise from opposite sides over 180 ms. An unchanged refresh leaves the last message in place. `sending.png` and `busy.png` show the 120 ms transition to pending progress.
- `jump-*`: an arrival while browsing history stays offscreen until Jump. `return-on-send*` checks the automatic return after sending from history. Both settle over at most 120 dp in 190 ms.
- `menu-*`: the actions lift within the Material popup on open and drop on dismissal (150/100 ms). These frames show the popup window alone.
- `screen-*`: the destination layer enters from the right and returns from the left over 190 ms. The fixture keeps the same conversation visible to isolate movement.

The other PNGs come from existing Robolectric tests. These are native graphics renders, not device recordings. The integrated Android Git tree is `2bc20e120c796269eb480e9f20a7418ae11e4ce8`, including the Hub image and menu changes from `9e23a2ee`.

From `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/../.local/reports/hub-chat-motion/frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline clean testDebugUnitTest assembleDebug
```

To check the archived XMLs from `android/`:

```sh
diff -qr -x binary app/build/test-results/testDebugUnitTest ../.local/reports/hub-chat-motion/xml
```
