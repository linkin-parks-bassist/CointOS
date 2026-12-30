# Android Hub · Agent Overview

The first row shows the percentage and token counts. The tick crosses the bar at the server's warning ratio. It extends above and below the track, with a contrasting edge so it remains visible after the fill passes it.

The role card uses **Persistent agent** and formats a local model such as `Qwen3.8-Flash-Next-Halogen` as **Qwen3.8-Flash-Next · Halogen (local)**. If `local_model` is missing, Hub uses `backend` or the short locality label. **Ephemera** follows **Manage agent**. Recent activity was removed entirely from Overview; Chat and Calendar retain their data.

## Server contract

**A CointOS server deployment is required** for the meter. The paired `overview` response adds `identities[].context.{used,limit,threshold}` for persistent and ephemeral agents. `cointos/dashboard.py` reads only the current execution's token counts from `context_controls`, using scheduler telemetry with receipt fallback and the backend window. `cointos/service.py` includes the numeric projection for paired clients. The unpaired response is unchanged. Older servers and missing counts leave the meter hidden.

`context_control.assess` records the warning ratio used by the controller. Without a recorded threshold, `_context_guard_threshold` in `cointos/service.py` uses `context_guard_threshold` (default **0.80**). A disabled guard produces no tick. The marker denotes the ratio warning: an output reservation plus the 4,096-token margin can trigger the guard earlier.

## Native Robolectric evidence

| Usage | App palette | Dark Material palette (meter crop) |
| --- | --- | --- |
| 48%, warning at 80% | [Overview](frames/context-light-48.png) | [Meter](frames/context-dark-48.png) |
| 96%, warning at 80% | [Overview](frames/context-light-96.png) | [Meter](frames/context-dark-96.png) |
| 64%, warning at 70% | [Custom threshold](frames/context-light-64.png) | |

`ContextOverviewTest` checks the fill boundary, tick position, keyline contrast, visible labels and absence of explanatory captions. Dark frames exercise a synthetic Material palette because the app normally uses Matte. These are test renders, not device captures.

## Reproduction

[Clean Android gate](gate.log): [exit 0](gate.exit). All 183 tests passed across [42 suites](xml/), with 0 failures, errors or skips. The XML files are unmodified Gradle output.

From `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/../.local/gate-frames
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest
```

From the repository root:

```sh
python -m pytest -o addopts='-p no:cacheprovider' -q tests/cointos/test_{dashboard,chat,hub_channel,context_control,context_rollover,flood_and_context_guard,dashboard_telemetry,live_telemetry,dashboard_activity_consistency}.py
```

[Server tests](server.log): 95 passed, 0 failed, 0 skipped, plus 5 passing subtests. No service deployment or phone installation was performed.
