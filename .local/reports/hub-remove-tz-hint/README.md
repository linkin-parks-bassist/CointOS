# Android Hub Calendar

The first date now heads the schedule list. The change deletes one text item from `AgentPage.kt` without changing time formatting.

[Calendar screenshot](calendar.png) from Robolectric API 35 with native graphics. A temporary Compose test supplied two timers in reverse order, checked both titles were visible and verified that no text contained “Next runs”.

The first run missed the chat composer during `SectionMotionTest.sectionDrag`. With `HUB_MOTION_FRAMES` set to a writable directory so the test draws intermediate frames, JDK 21 `./gradlew --offline --no-daemon clean :app:testDebugUnitTest :app:assembleDebug` passed with 164 tests in 40 suites, including the temporary test. None were skipped.
