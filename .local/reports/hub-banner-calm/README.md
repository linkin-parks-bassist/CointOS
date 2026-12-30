# Android Hub connection notices

`Design.kt` painted `Notice` salmon (`#FFE1DF`) whenever the caller supplied Retry. That made the action determine the severity. Source inspection identified these triggers, without assuming which screen David saw:

* Directory and Dashboard: a roster fetch or processing exception. `loadRoster()` used to clear the error **before** each request, so even a sustained failure could cycle off and on. Directory checks every 15 seconds, while AgentPage refreshes every 10 seconds. Explicit sync and navigation can trigger extra requests.
* Dashboard and agent Overview: an overview fetch failure except HTTP 404. Dashboard also showed a separate notice for a failed visible hardware metrics poll except HTTP 404. The rates stream itself does not render this banner.
* Transcript: a fetch or parsing exception, or an execution mismatch when paging backwards. Retry was present unless scrolled away. At the live edge a successful poll could undo the previous failure after only 500 ms, sooner if chat advanced. The bright row displaced a dark terminal on each transition.
* Chat: after an earlier frame or with cached messages, a stream exception that survived the existing three-second grace, or an immediate terminal 404 if a prior frame had been received. Without data the first-load error is a placeholder. A separate unconfirmed previous send with a saved failed draft has Retry too, but represents a delivery decision rather than connectivity.

Each connection source now uses `ReconnectNotice` independently. Repeated errors preserve the three-second deadline, whereas success cancels it. Roster and overview recheck transient I/O failures after 750 ms because the ordinary refresh interval exceeds the grace period. Metrics retry after one second during grace and keep the last gauges until the outage is confirmed. The neutral row uses the terminal palette on Transcript. Entry takes 220 ms and recovery fades and collapses over 250 ms. Execution changes and conversation removal remain immediate, while the unconfirmed send retains its distinct warning.

`TranscriptScreenTest.transcriptFlapsStayQuietButSustainedFailureFadesAfterRecovery` drives real Compose polling under Robolectric with two brief outages, a sustained outage and recovery. It checks retained content, the warning during exit and its eventual removal. Existing chat model and stream tests remain intact.

## Gate

From `android/` with JDK 21, Android SDK and an existing `HUB_MOTION_FRAMES` directory exported before Gradle started: `./gradlew --offline clean testDebugUnitTest assembleDebug`. See `build.log` and `xml/` for the complete run.

151 tests passed across 36 suites, with zero skipped, failed or errored. The motion tests generated six PNGs. The archived XMLs match the Gradle outputs byte for byte.
