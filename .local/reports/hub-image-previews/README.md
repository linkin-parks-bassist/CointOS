# Android Hub image previews

Source: `aa7b586f4dc7fa2cd65aa5d8f87c0b9407fc0311`. The clean offline gate passed **154 tests in 37 suites** with zero failures, errors or skips. `build.log` is the complete combined Gradle output. Every XML in `app/build/test-results/testDebugUnitTest/` was parsed and compared byte for byte with its copy in `xml/`, including a filename-set check. Debug APK SHA-256: `79e258209aa6f068766bcc458c92d67de3df3e9ae84a20e272bb310413b23c10`.

From `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/../frames-integrated
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline clean testDebugUnitTest assembleDebug
```

`before.png` and `after.png` show the same generated 1600 × 900 PNG in a 360 × 740 dp xhdpi conversation (API 35, Robolectric native graphics). The baseline used `4cb8be23` production code with the chart capture added. The 720 px limit forced a 4× sample to 400 × 225 before enlargement to the 597 px tile. The new test verifies the original 1600 × 900 decode before opening the viewer. Both views reuse that bitmap. For oversized images the viewer budget remains 2048 px per edge and 4 MP. On API 28+ the decoder targets that budget directly: `ChatImagesTest` verifies a 1080 × 2400 portrait at 921 × 2048. API 26–27 retain power-of-two sampling within the viewer budget.

`InlineMediaTest` compares clickable labels in order against a held caption. Holding the image adds Save to device, while tapping opens a viewer with the same five actions in its top-right overflow. The test checks Details and returning to the composer via Reply. For both Save routes it verifies the Create Document filename and MIME type, returns a local URI and checks the saved bytes against the original SHA-256. These are simulated picker results, not a physical device test.
