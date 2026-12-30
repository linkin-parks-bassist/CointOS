# Android Hub composer reply check

`gradle.log` records `testDebugUnitTest assembleDebug` with Java 21 in `android/`. The test counts come from `app/build/test-results/testDebugUnitTest/TEST-*.xml`.

The screenshot fixture uses `android/ime-test/build.sh` in disposable copies of the Android project at `0c2f6867`. Replace `ime-test/ImeActivity.kt` in both copies with the file here. For the after build, also copy this change’s `Conversation.kt`, `Files.kt` and `ReplySwipe.kt` over the originals. The two build logs correspond to those isolated APKs.

On HubOTA34, install each `app/build/ime-test/fixture.apk` in turn and start `org.cointos.hub.imetest/org.cointos.hub.ImeActivity` with `--ez image false` or `--ez image true`. The fixture selects a synthetic message through `Hub.attachReply` in the production `Conversation`. It seeds the viewer cache with a 1600 × 1000 sunset so the thumbnail exercises local decoding without requiring a live conversation or pairing.

`comparison.png` shows cropped captures in order: text before and after, image before and after, then dismissal. Full captures are `before-text.png`, `after-text.png`, `before-image.png`, `after-image.png` and `after-dismiss.png`. Both new strips reach x=0 and x=1079 at y=1603. Only the selected image produces sunset pixels there. Tapping the X at (995, 1603) removes the strip.
