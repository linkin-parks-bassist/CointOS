# Hub model visibility

The [hosted child Overview](frames/model-hosted-overview.png) names the backend on the card and under the running indicator. The [persistent agent](frames/status-openai-gpt-6-3-astra.png) shows the same backend on the directory row and header without changing `Running · 3 jobs`. The [local fixture](frames/status-qwen4-35b.png) shows the local model rather than the backend alias. `AgentMenuTest` also checks the hosted child row before navigation.

These native Robolectric fixtures use the paired overview projection introduced in `0946c6fa` for identities and children. An older server that omits the fields cannot supply a model name.

Foreground gate from `android/` at `6f98427d` on `64d106e9`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/../.local/visibility-overview
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon --max-workers=2 clean assembleDebug testDebugUnitTest
```

The gate exited 0. All 177 tests passed with no skips. Run `python3 verify.py` here against the original Gradle outputs to compare all 41 committed suite files byte for byte.
