# Android Hub voice gestures

Commit `3bbc581911dc19a9608301a168ddb4e4d4dc1615` replaced the 90 dp upward lock with immediate cancellation at 70 dp. The composer now measures travel from the initial mic press:

- At 90 dp up, recording locks. Lifting leaves it running until ✓ finishes and sends or × discards.
- At 70 dp left, capture stops immediately. Returning to the mic cannot undo the discard. If both thresholds first register in one event, discard wins.
- Below both thresholds, release sends the transcript with the draft. Blank transcripts leave the draft unsent.

## Verification

Source `695380e0f82f2f712c16cc3ad4c788a0ff13f518`. OpenJDK 21.0.13.1, `HUB_MOTION_FRAMES` set to this report’s `frames` directory, `cd android && ./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest`: exit 0. Across 43 JUnit suites, **185 passed, 0 failed, 0 errors, 0 skipped**. SHA-256 comparison confirmed that all 1549 previously tracked test XMLs remained unchanged. The local report directory retains the XML results, `build.log` and `build.exit`.

`VoiceHoldTest` exercises the recorder lifecycle with temporary files and fake transcription. `VoiceGestureTest` drives the real Compose mic and locked controls with Robolectric touch events at xhdpi. No phone microphone was used.

- [Hold](frames/voice-hold.png)
- [Locked after lift](frames/voice-locked.png)
- [Discarded before lift](frames/voice-cancel.png)
