# Manage agent: local scheduling without a model picker

[Before](before/manage-agent.png) · [After](after/manage-agent.png)

Both frames render the production `AgentEditor` with Robolectric native graphics on API 35 at 390 × 800 dp, xhdpi. The test uses a synthetic persistent agent with a schedule and an older server's nonempty route list. The baseline uses `1f72c7b4` with capture instrumentation. The new screen keeps Local scheduling under Resources even when an older server supplies model rows. The test checks both removed labels, the order of remaining controls and the schedule, pause and stop actions.

## Android gate

Run from `android/`:

```sh
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk
export HUB_MOTION_FRAMES=$PWD/../.local/reports/model-menu-removal/after
mkdir -p "$HUB_MOTION_FRAMES"
./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest
```

[Full log](gate.log) · [Exit](gate.exit) · [Baseline capture log](before.log)

Android tree `58deb0dbda2aeec3a8881ac69d31d4bbc544c9c8` built successfully (exit 0). All 169 tests passed in 40 suites with zero failures, errors or skips. The [40 XML files](xml/) match the entire Gradle `app/build/test-results/testDebugUnitTest` set by filename and byte content.

An earlier build overlapped a rebase that introduced the composer alignment test. Its four-line frame was byte-identical to the old composer fixture, so the new test correctly failed. The archived gate uses a clean build of the settled source tree.

## Server and revival

[Server tests](server.log) · [Exit](server.exit). From the repository root, run `python -m pytest -q -m '' tests/cointos/test_ephemeral_context_preservation.py tests/cointos/test_model_routing.py tests/cointos/test_hub_channel.py`. All 20 tests and three subtests passed. The log includes aiohttp warnings and quick-test timing notices; this run includes slow tests.

Settings keep `models: []` for older clients, while the existing binding determines the context limit. Delegation retains its own catalog. The revival test retires a duplicate local route between original execution and revival against an isolated scheduler. Because revival already resolves current alternatives, a hosted primary gets one canonical local fallback and a local primary does not fall back to itself. Both retain the identity-specific alternative. The test checks that neither store rewrites the original fallback list. This takes effect once the scheduler loads the updated catalog, not when its file changes.
