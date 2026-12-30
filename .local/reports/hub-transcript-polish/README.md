# Android Hub transcript

| Robolectric fixture | Before | After |
| --- | --- | --- |
| 320 dp AgentPage | [Clipped label](before/tabs.png) | [Full Transcript label](after/tabs.png) |
| 390 dp live tail | [Raw briefs and turn count](before/events.png) | [Events and labeled fields](after/events.png) |
| 390 dp scrolled up | [Paused banner](before/history.png) | [Chat’s jump button](after/history.png) |

These are native-graphics API 35 captures using synthetic data, not phone screenshots. The baseline is `b9d24473` with just the two new capture fixtures, without post-change assertions. The empty AgentPage in the tab test is intentional because that test has no server. The tab fixture checks actual TextLayoutResult overflow. The history fixture scrolls the reverse list to index 5, taps the arrow and verifies the newest result is visible again. The parser tests cover voice, jobs, flags, multiline text and malformed payloads while keeping assistant quotations literal.

## Clean gate

From `android/` with JDK 21, ANDROID_HOME set to the SDK and HUB_MOTION_FRAMES set to a writable absolute directory:

```sh
./gradlew --offline --no-daemon clean testDebugUnitTest assembleDebug
```

Android tree `92977ff6e63dd7ba8765469b35f9a066f1307bf0` passed 166 tests across 39 suites without skips or failures. See [all 39 JUnit XML files](xml/), [suite counts](tests.tsv), [log](build.log) and [exit status](build.exit). Debug APK SHA-256: `eb8f0c049d2066718da913695dcb9fa9923dbf01e78119841b7e3402c435cb36`.
