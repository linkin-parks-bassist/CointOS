# Hub message actions

Source: `b47842e7d0108fb6f15343b94899410aaecec44b`. From `android/` with the Android SDK available and an existing writable capture directory:

```sh
JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 HUB_MOTION_FRAMES="$PWD/.gradle/menu/frames" ./gradlew --offline clean testDebugUnitTest assembleDebug
```

All 150 tests passed with no failures, errors or skips. `xml/` contains all 36 test result XMLs. Debug APK SHA-256 (`app/build/outputs/apk/debug/app-debug.apk`):

`6e39beff559b92be9e39d4b7ab66768933cbc1c421ef0beec61c5bdb83c2d9a6`

`MessageMenuTest` holds sent and received bubbles to check the four actions. It checks clipboard text, event details, draft preservation and the original sent ID in a self-reply submission. A hold on a file forwards two cached fixtures into another agent’s existing draft. The fake uploader interrupts the second upload so the test can verify that retry keeps the first staged URL and publishes both copies. `InlineMediaTest` verifies that the four actions coexist with Save on an image hold. The layout test compares the sent and received quote gaps. `SectionMotionTest` verifies that Chat lacks the Transcript button while a left swipe still opens Transcript and rightward reply drags still work.

## Limits

Robolectric uses synthetic messages and a fake publisher, so these tests do not demonstrate live delivery or physical-device gesture behavior. Forward prepares an editable draft rather than sending automatically. Copy uses file names for attachment-only messages. No OTA, service restart or ADB operation was performed.
