# Agent page motion

`before/drag.png` and `after/drag.png` show the same 48% leftward drag, before lifting the finger. The original Overview stayed still. The new page reveals Chat beside it. `after/release.png` shows the continuation 96 ms after release on the Compose test clock. These are native Robolectric renders of `AgentPage` on API 35 with synthetic data, not measurements of device frame rate. The baseline is `403c2797`.

`SectionMotionTest` injects touch events with the clock paused. It checks the composer position before and after release, Chat's hidden tabs, rightward reply selection, cancellation, Calendar navigation in both directions and the header shortcut. To capture its PNGs, set `HUB_MOTION_FRAMES` to an existing absolute output directory when running the test. The baseline used the same drag with the new assertions omitted.

## HubOTA34 recordings

`before.mp4` and `after.mp4` are video-only captures of the isolated fixture on API 34, port 5580. The original stayed on Overview through the first three gestures and finished on Chat. With finger tracking the route was Overview → Chat → Calendar → Chat → Overview. The recordings use the same input sequence, but Android screenrecord omits idle frames, so their durations differ.

For each build, substitute this directory's `ImeActivity.kt` into a disposable copy of `android/ime-test/` and run its `build.sh`. This renders the production `AgentPage` with a sample agent and no live selection. Start the fixture and record at 540×960. On the 1080×1920 display, run four 700 ms horizontal swipes at y=900, twice from x=920 to 160, then twice from 160 to 920, with 650 ms between gestures. Test on an idle emulator only.

JDK 21 `testDebugUnitTest assembleDebug`: 113 tests passed with no skips. The read-only emulator was stopped and `pgrep -ax adb` returned no processes after `adb kill-server`.

## Continuous reply motion

`reply.mp4` shows HubOTA34 on port 5596 with the `hub-reply-ui` fixture minus its preset `hub.attachReply` call, using an isolated `org.cointos.hub.replymotion` application ID. The capture used the reply motion changes on `0a7e1968`, before concurrent inline image updates. A 136 px pull on “Meet at six?” retreats without committing. A 480 px pull opens the text strip. After dismissal a 370 px pull opens the image strip, which also springs closed on dismissal. The test checks intermediate bubble coordinates at five drag positions and verifies that reversing before release leaves no reply attached.
