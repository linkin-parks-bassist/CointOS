# Hub list menus during a scroll

`ListMenuGesture` observes vertical user scrolls at the list rather than measuring only the finger’s position relative to a moving row. A pause cannot re-arm a menu because the next down resets the latch. The observer consumes no scroll distance. The timeline supplies the same guard to message and document holds and both inline media states. Directory rows use their own list’s guard. Full-screen viewer gestures remain separate.

## Behavioural checks

`MessageMenuTest` drives 16 small moves, verifies real row displacement and advances the Compose clock by 1.2 seconds without releasing. It checks for no popup, continued chat scrolling and a successful fresh hold. The directory test also rules out accidental selection. A stationary chat hold opens actions before release, after which Reply must target the held event. A separate test interrupts a real list drag with `stopScroll` and confirms that the guard remains closed while the list is idle until another down. The chat pause sequence alone also passed on the prior recognizer, so it does not establish a reproduction on hardware. Existing file and inline media tests exercise stationary actions.

## Clean gate

From `android/`, with JDK 21 and `HUB_MOTION_FRAMES` set to a writable frame directory, run `./gradlew --offline clean testDebugUnitTest assembleDebug`. `build.log` retains the full output and `build.exit` records the exit status. The earlier run without frame capture missed the composer in `SectionMotionTest` and showed that `requestScrollToItem` did not interrupt the test drag. The cancellation test now uses an explicit priority override. The captured run does not establish timing reliability without capture.

The clean run on Android tree `b65960479b81016873e6cc5ac0bffc9a10b2be2a` passed all 163 tests across 39 suites with no skips, errors or failures. Each XML under `xml/` matched Gradle’s original by filename and bytes. The debug APK SHA-256 was `27e19b150ec4ac75ed5ad81dd42941323782abecfb92dbe59d08961c098c2207`.
