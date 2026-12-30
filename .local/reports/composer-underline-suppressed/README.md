# Android chat composer: no Material underline

The message field inherited the theme accent as its focused indicator. The composer now overrides the focused and error indicators on a copy of `fieldColors()`. The shared colors already make unfocused and disabled indicators transparent, so other fields retain their original styling.

`SectionMotionTest.composerHasNoIndicatorWithOrWithoutFocus` renders the production composer in native Robolectric graphics (API 35, 390 × 800 dp, xhdpi). It asserts focus through Compose semantics and samples the lower edge after 320 ms in each state. The [unfocused](composer-unfocused.png) and [focused](composer-focused.png) frames have surface color `#FFFDFB` across all 864 pixels at x=112–543, y=124–125 (inclusive). The outer border remains at y=126–127.

The [focused baseline](../composer-send-centring/after/composer-single.png) from `e69439f7` shows `#9F3B52` across those 864 pixels. The [single-line frame](composer-single.png) retains the newer 14sp type from `49174512`, so the text also differs from that baseline. The same fixture checks Send alignment as the field grows [with](composer-attachment.png) and [without](composer-multi.png) an attachment.

## Clean gate

On `64157482` based on `823ff16c`, the JDK 21 gate exited 0. The debug APK built and all 176 tests passed across 41 suites with zero failures, errors or skips. Every archived XML matches `android/app/build/test-results/testDebugUnitTest/` by filename and byte content.

Run from `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/build-frames
mkdir -p "$HUB_MOTION_FRAMES"
d=../.local/reports/composer-underline-suppressed
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```
