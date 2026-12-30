# Delegated activity in Hub

An idle parent with three running jobs now reads **Running · 3 jobs** on Home and in the agent header. A matching context hold takes precedence as **Refreshing context**, while the suffix still reports running jobs. Paused and terminal states retain their own labels. The details dialog still reports the execution’s own phase.

The paired overview adds `active_children`, `refreshing_context` and `address`. Each persistent identity counts distinct current running job origins across its tree. An ephemeral agent counts its immediate running children. A replaced execution keeps its original ID for older clients but has a null address so it cannot overwrite its successor. The new parser falls back to ID when older servers omit the address. Neither the scheduler phase nor the polling intervals changed.

## Evidence

`AgentMenuTest.homeAndAgentHeaderShowDelegatedWorkAndContextHolds` puts Home above the agent page in one native Robolectric fixture. It asserts that both labels are displayed and that Idle is absent during delegated work. The six [captures](frames/) cover three running jobs, one running job, context handoff, pause, a running parent and an idle parent. These are test renders, not device observations.

`test_paired_overview_tracks_running_origins_and_matching_context_holds` exercises the paired handler with stored parentage and synthetic scheduler summaries, including replacement, nested work, stale holds and completion. The dashboard, chat and Hub channel suites passed all 36 tests including slow tests ([server log](server.log)).

## Clean Android gate

From `android/`, with JDK 21:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
d=$PWD/../.local/reports/status-active-children
export HUB_MOTION_FRAMES=$PWD/../.local/status-frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

Exit 0. All 171 tests passed across 40 suites with zero failures, errors or skips. `python3 verify.py` compares the full committed XML set byte for byte with the original Gradle output, whose timestamps are run-specific.
