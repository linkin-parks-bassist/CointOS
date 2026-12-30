# Inline Hub reply

The quote unfolds inside the same rounded surface as the typing row. The send button stays beside that row. The resisted swipe, release threshold and spring from `38712526` are unchanged.

`inline-quote.png` and `dismissed.png` are native Robolectric renders from `SectionMotionTest` at 390 dp width. The test checks five distinct drag positions, reverses without attaching a reply, then commits a second drag. It verifies that the sender quote and input fit inside one composer with the quote above the input. Cancelling preserves the draft. `photo.png` is a 360 dp render from `InlinePhotoReplyTest` with the Hub theme and a real cached PNG. The test checks the thumbnail and verifies that dismissing the quote leaves the text field at exactly the same coordinates.

From `android/`, run `HUB_MOTION_FRAMES="$PWD/../.local/reports/hub-inline-reply" JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 ./gradlew testDebugUnitTest assembleDebug` with the SDK available. The suite passed all 141 tests. The test frames use synthetic conversations, not a live account.
