# Ephemeral model labels

The paired overview adds `backend` and `local_model` to each identity and child. The unpaired preview keeps its existing allowlist. Hub shows the local model name when available, otherwise the backend. Older servers leave the header unchanged.

`AgentMenuTest.ephemeralHeaderShowsCurrentHostedOrLocalModelWithoutOpeningOverview` renders the chat header for a replacement execution at its original address. It checks that the retired backend never appears and that an older payload clears the label. Native Robolectric captures: [hosted](frames/model-hosted.png) and [local](frames/model-local.png).

The dashboard, chat and Hub channel suites passed 36 tests including slow cases (`python -m pytest -q -m '' tests/cointos/{test_dashboard,test_chat,test_hub_channel}.py`, [server log](server.log)). The paired handler test covers both backend types and the unpaired projection.

## Android gate

From `android/`, in the foreground:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/../.local/model-frames-retry
d=$PWD/../.local/reports/ephemera-model-label
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest > "$d/gate.log" 2>&1
echo $? > "$d/gate.exit"
```

The clean run on `0946c6fa` exited 0 with 177 tests across 41 suites and no failures, errors or skips. An earlier run on the previous version timed out awaiting the transient banner in `ApprovalTest.expiredRequestDisappearsWithoutBanner`. The full gate passed without changing that test.

Run `python3 verify.py` here against the original Gradle output to check the complete committed XML set byte for byte. Fresh runs have different timestamps.
