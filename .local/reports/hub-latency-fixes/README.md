# Android Hub interaction latency

Taps now select a page without composing intermediate tabs. Swipes still follow the finger. Manage shows the last successful settings for this agent in the current Hub session while it refreshes. A cold open waits for the server, as does the reload after a confirmed change. Delegation, schedules and the Settings agent picker now compose rows in bounded lazy lists.

## Robolectric comparison

Median elapsed milliseconds [minimum–maximum]. Deltas subtract the unrounded before median from the after median. These are host measurements, not phone frame times.

| Action | Before (ms) | After (ms) | Change (ms) |
|---|---:|---:|---:|
| Overview → Chat | 42.01 [29.39–47.80] | 35.64 [30.40–43.74] | −6.37 |
| Repeat Manage with 200 ms injected delay | 229.60 [221.07–234.96] | 39.33 [34.64–65.04] | −190.27 |
| Expand 96 delegation choices | 28.12 [21.55–41.51] | 28.88 [25.33–31.41] | +0.76 |
| Expand 384 delegation choices (stress) | 64.79 [43.69–102.82] | 31.69 [27.53–47.95] | −33.10 |

The baseline is `aac1ff70e0ae532d3c974265e4afff673da923a7` with only the probe added (all 90 original Android blobs checked). Commit `114774e9` removed the standalone Model section, so the 96-choice workload uses the remaining picker inside Delegate a task. The comparison applies only the five production Kotlin changes to that baseline. Both runs used identical test source (SHA-256 `9f49f047a769f19501670f6bb7c0ba3e5a0f0669eb8d5d7497df9dd025d3fa58`). See [before.xml](before.xml) and [after.xml](after.xml) for `TIMING` rows (action, zero-based cycle, elapsed nanoseconds) and `ROWS` counts.

- **Chat:** Each tap opened the composer with 50 alternating short and long messages. An in-memory OkHttp interceptor counted two HTTP legs per tap on the baseline and none after the change across all 18 trials. Roster and live chat were local fixtures. The return tap on the header is outside the timed interval.
- **Manage:** A button opens the real sheet. Each settings exchange includes an artificial 200 ms delay on the response to the POST. Timing ends after “Delegate a task” appears and the UI settles. The fixture waits for the alternating availability notice before closing, so every refresh must reach the UI. All eight warm opens still showed “Syncing settings…” at the end of timing. The saving depends on transport latency and does not estimate a phone’s network delay.
- **Choices:** The probe opens the nested list, counts matching semantics nodes before scrolling, selects the last choice, filters by a display label and checks the resulting delegation payload. All 18 expansions had 96 matching nodes before versus five after. Only expansion is timed. The 96-choice median was 0.76 ms slower despite the smaller row count. To check scaling, a separate [stress comparison](stress/) ran only `modelChoices` with the count changed from 96 to 384 and the final index from 95 to 383. It produced 384 versus five nodes in all 18 expansions. Both counts are synthetic, not measurements of the live catalog.

Robolectric 4.16.1, API 35 native graphics, 390 × 800 dp at xhdpi. `System.nanoTime()` spans the action through Compose idle and `View.draw` into a reused bitmap. The activity draw excludes the separate modal window. Compose advances animation time virtually. Chat and choices use 12 samples after six warm-ups; Manage uses seven after two. Separate JVMs and host load can affect these numbers.

To repeat the comparison, copy `HubLatencyTest.kt` into an archive of the baseline. On a second copy apply the implementation commit’s `android/app/src/main` diff. Run each from `android/` with the environment below, setting `HUB_LATENCY_BASELINE=1` only for the first copy. The baseline flag changes the expected call and row counts as well as the post-timing scroll action. The clean gate also runs a fourth test that blocks the background response until a draft is entered, so it checks that the settings update preserves user input without depending on a timing threshold.

```sh
./gradlew --offline --no-daemon :app:testDebugUnitTest --rerun-tasks \
  --tests '*HubLatencyTest.overviewToChat' --tests '*HubLatencyTest.repeatManage' \
  --tests '*HubLatencyTest.modelChoices'
```

## Clean gate

The clean gate includes the concurrent status changes from `93df4405`, which the paired comparison excludes on both sides. From `android/` with JDK 21.0.13.1, `ANDROID_HOME=$HOME/Android/Sdk` and `HUB_MOTION_FRAMES` set to an absolute writable directory:

```sh
./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest
```

Android tree `111b96e0be936340005063e4ae26c7c928766c74` passed all 175 tests in 41 suites with zero failures, errors or skips. The [XML directory](xml/) matches Gradle’s `app/build/test-results/testDebugUnitTest` by filename and byte content. See the [build log](gate.log) and [exit status](gate.exit). Debug APK SHA-256: `1a6addc772d75bf0c756a683c1c279b6d37190030d7f685afe5c0a93051894f8`.
