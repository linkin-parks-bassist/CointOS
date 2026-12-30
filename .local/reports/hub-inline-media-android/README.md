# Android Hub inline chat media

Source: `fa24eebf9f04af5bd472d307fbf5c00fd228f76b`. From `android/` with OpenJDK 21 and `HUB_MOTION_FRAMES` set to an existing output directory:

```sh
./gradlew --offline clean testDebugUnitTest assembleDebug
```

The clean gate passed 147 tests with zero failures, errors or skips. `xml/` contains all 35 Gradle test result XMLs. Debug APK SHA-256: `19822c6bfb23087c771c1f01be6845b1af48c623f03399b04416b29d6c846870`.

`InlineMediaTest` runs the conversation on Robolectric API 35 at 360 × 740 dp. It measures decoded PNG and rotation-adjusted video tiles above the caption, checks equal widths across different aspect ratios, and finds paperclip rows only for PDF and HTML. Touch taps open the corresponding full-screen viewers. Long-press and three-dot actions on the image both launch Android’s Create Document picker through Save to device with the original filename. The video test exercises Play, the Controls affordance and the three-dot Save route.

The video fixture uses shadow metadata, so these checks do not establish hardware decoding, audio output or native transport behavior on a phone. The picker checks stop at intent dispatch. The app uses platform codecs, displays still previews for animated images and falls back to retry with Save when decoding fails. No device installation or OTA publication was performed.
