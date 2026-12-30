# Android Hub website theme

`Design.kt` maps the [website tokens](../hub-visual-language/README.md) to Material 3 and draws the warm canvas glow, paper cards and dark rules. Chat pairs 16 sp system sans text with 13 sp timestamps. Outgoing cards use the dark transcript palette so attachment links and quotes remain legible. The terminal keeps monospace text and distinct status colours.

## Rendered examples

| Fixture | Before | After |
| --- | --- | --- |
| Incoming and outgoing cards | [Before](before/send-rest.png) | [After](after/send-rest.png) |
| Photo, reply and enabled Send | [Before](before/photo.png) | [After](after/photo.png) |
| Agent header and inline reply | [Before](before/inline-quote.png) | [After](after/inline-quote.png) |
| Terminal | [Before](before/transcript.png) | [After](after/transcript.png) |
| Timestamp baseline and receipt | [Previous palette](../hub-timestamp-polish/after.png) | [Website palette](bubble.png) |

These are Robolectric native-graphics captures of synthetic fixtures, not device screenshots. The [before frames](before/) come from `6ba8f0de` except for `events.png`, `history.png` and `tabs.png`, which use the unthemed captures from `ab81cae6`. Some original fixtures, including the agent header, inherited Material defaults rather than the app theme. The [after frames](after/) use the production `HubTheme` during the clean run. Use `send-rest.png` and `photo.png` for direct comparisons with the previous app theme.

## Verification

OpenJDK 21.0.13.1 ran all 47 actionable tasks and assembled the debug APK. All 165 tests passed across 39 suites with no skips. The archived XMLs match Gradle’s output byte for byte. Both motion frame sets contain the same 29 filenames.

Tested Android Git tree: `5cbe899c4ea6bfe7340dab9b9f028f0f9d106905`. Debug APK SHA-256: `eed9cde81f14adb05e24179d22dab99655a0b46843274729a9d52bbb9a3e542a`.

The separate baseline fixture uses the clock alignment and receipt overlay from `3e300eee`. Its themed capture includes a draft so the test can sample enabled Send.

`BubbleTimestampTest` samples pixels from both message cards, the composer and enabled Send. It reads Compose text layouts to check colours, font sizes, line height, timestamp contrast and wrapping. `ChatAppearanceTest` checks contrast across the light palette.

From `android/`, with the Android SDK and Gradle dependencies cached:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME="$HOME/Android/Sdk"
export HUB_MOTION_FRAMES="$(realpath ../.local/reports/hub-android-theme/after)"
export HUB_BUBBLE_FRAME="$HUB_MOTION_FRAMES/../bubble.png"
bash gradlew --offline clean testDebugUnitTest assembleDebug
```

[Full build log](build.log) · [Exit code](build.exit) · [All JUnit XMLs](junit/)
