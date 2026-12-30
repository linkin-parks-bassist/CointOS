# Hub Transcript: pacing live replies

Android’s `AgentPage.kt` selects `Transcript` from the tab strip. The browser opens `/dashboard/transcript` from a link instead. The native viewer consumes SSE lines as they arrive, but `chat.py` serves a snapshot of up to 30 messages. Hub used to show each updated page all at once. Unless a chat message wakes it, it waits 500 ms after each response before reading again.

`TailAppend.kt` now reveals the last assistant text or thought in up to nine steps. The first step starts immediately, so eight 48 ms delays span at most 384 ms of scheduled delay. Only the growing line reads the changing prefix. The list keeps the complete snapshot, so a faster response catches up to the previous result without queuing animations. Initial history, changes of execution and non-prefix edits to the same line appear immediately. This changes presentation, not network latency or the server’s token rate.

## Native graphics comparison

`TranscriptScreenTest.growingAssistantTail` uses three synthetic snapshots on API 35 at 390 × 800 dp. The [before frames](before/) come from `1f72c7b4` with the capture fixture and no smoothness assertion. The [after frames](after/) use the same responses and capture times. Both runs read exactly three times. At 128 ms intervals from 448 to 1472 ms the baseline shows three distinct images, whereas the new version shows nine. Pixel comparisons confirm identical first and final frames. The [change trace](after/tail.tsv) records the visible text at each change sampled every 16 ms of Compose test time.

![Cropped live tails by time](comparison.png)

## Clean gate

From `android/` with JDK 21, `ANDROID_HOME=$HOME/Android/Sdk` and `HUB_MOTION_FRAMES` set to an absolute writable directory:

```sh
./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest
```

The trace shows nine visible changes from 544 to 928 ms and another nine from 1040 to 1424 ms. Every within-batch interval was 48 ms, with 112 ms between bursts. These are virtual-clock timings, not phone measurements.

JDK 21.0.13.1 built Android tree `c263a61c7c825122a18166a47da6cc81889ba119`. All 168 tests passed across 39 suites with zero failures, errors or skips. The [39 XMLs](xml/) match Gradle’s `app/build/test-results/testDebugUnitTest` by filename and byte content. See the [gate log](gate.log), [exit status](gate.exit) and [baseline log](baseline.log). Debug APK SHA-256: `13f43d5b5693a88e773c57c0dc56bcf4150f523ecb874cbdd327f17eab8c9980`.
