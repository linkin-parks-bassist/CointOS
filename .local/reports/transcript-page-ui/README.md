# Live transcripts · 30 December 2026

The earlier TUI restyle (8e130de7) was Android-only. The web dashboard previously opened Chat or a native terminal. The scheduler’s retained export exposed whole messages, so polling it faster alone could not show a partial sentence.

## Changes

- **8cb9cde0** puts Chat → Transcript → Overview → Calendar on one Hub pager. Chat stays at the physical left edge to reserve rightward message pulls for the resisted reply strip. Transcript keeps the dark TUI palette, aligns content on a 24dp gutter and uses 18sp body text with 17sp disclosure headings. Thought starts open. Tool headers toggle labelled input, output and error rows. Stable turn/part keys preserve disclosure choices across ticks.
- **39059652** adds the authenticated loopback reader at `/dashboard/transcript?to=ID`, linked from Working Now and local Chat. Its 18px monospace layout wraps narrow screens. Both clients sample a native viewer subscription every 500 ms after the previous read finishes. The controller overlays unfinished text and available reasoning on retained history and releases the subscription after eight seconds without readers. Android keeps its encrypted route and row schema. No event producer or event payload changed.
- **01c6b456** keeps the paired request and JSON decoding off the UI thread while allowing headless tests to supply pages on the Compose clock.

## Verification

After `cointos restart cointos`, headless Chromium against `http://127.0.0.1:4222` returned:

```
/dashboard 200
/dashboard/chat 200
/dashboard/transcript 200
live font 18px overflow 0 (390×844)
history 60 last index preserved true (30 before paging)
real tool toggle OK
fixture thought + tool toggles OK; page errors 0
```

`before.html` is the original HTTP Chat markup. `after.html` is the new reader’s HTTP markup. `browser-fixture.png` and `transcript.png` show synthetic content so the screenshots disclose no live transcript. `inline-quote.png` shows the reply fixture.

The web regression run included dashboard, Hub channel, transcript, chat, file and Chromium two-tab/image tests with the slow-test exclusion disabled: **68 passed, 36 warnings, 8 subtests passed**. Gradle `--offline :app:assembleDebug :app:testDebugUnitTest` built successfully with **147 tests, zero failures or skips** (android-tests.txt). SectionMotionTest performed real Compose swipes through all four pages in both directions, including the Chat boundary, reply cancellation and a committed quote. TranscriptScreenTest verified growth, both disclosure types, persistence and history paging. No OTA publication or physical handset installation was part of this change.

## Simultaneous live proof

At 11:28:35 UTC, both readers observed the same running job without navigation or refresh. `live.cjs` required the same message ID, strict prefix growth and exact DOM/HTTP equality. Chromium at message index 136 showed **73 → 203 → 379 → 481 characters** in 1.67 seconds (`live.log`). `LiveTranscriptTest.kt` ran as a separate Robolectric test with the real Hub HTTPS paired exchange. It required the same turn count (137, corresponding to zero-based index 136), prefix growth and a Compose semantics match: **17 → 73 → 95 characters** (`android-live.log`). The test advances Compose’s virtual clock, so its timestamps do not measure handset polling cadence. The live probes take `HUB_LIVE_JOB`; Android also takes `HUB_LIVE_LOG`. They are separate from offline regression tests.

Live evidence covers actual text, not synthetic typewriter animation. This provider sent empty reasoning bodies, so disclosure of nonempty reasoning was checked using fixtures. Only exported reasoning can appear. Opening midway through a part can initially show a suffix until the full retained message lands.
