---
status: green
revised_at: "2026-12-19T03:47:54+00:00"
---

Use `journalctl --user -u dictate.service` for voice stop reasons and elapsed seconds (release received, toggle off, other command, premature capture end or worker exception). The daemon received a hold release after 60.75 seconds. This establishes the input path as the source of that stop. It cannot prove what happened physically.

For a draft stuck during quiet, look for `voice: pause finalized` in the user journal. It distinguishes empty recognition, waiting for punctuation, deferred delivery and sent messages without logging the words. The two-second punctuation check uses the final word, which can differ from the draft. It strips closing quotes and brackets and accepts !, ? or a single period excluding common abbreviations. Continued quiet queues a three-second flush behind that decode, logged as `voice: three-second pause` when words remain. `scripts/dictation/check-controls` checks delivery before toggle-off after a recipient switch. The meter measures sound while Silero identifies speech. `scripts/dictation/check-controls` exercises the installed Silero and Parakeet with generated speech in silence and seeded noise, and verifies delivery before stop in an ongoing toggle.

Use `journalctl -u dictate-hotkeyd` to check the HP 03f0:5341 receiver during ordinary use. David declines a timed manual test. For agent holds only, `HPRelease` in `scripts/dictation/dictate-hotkeyd` checks for a 58–62 s release with Ctrl up at the same event timestamp and no active keys. The helper opens that keyboard interface’s hidraw node to check just the next report for eight zero bytes. Linux evdev normally suppresses duplicate releases. Logs give timing and the all-up classification without key contents.

The first qualifying hold stops normally. A duplicate all-up at least 250 ms later enables deferring future matching releases until the next keyboard report. Any next report ends a deferred hold. A nonempty or too-early report clears the inference, as does a helper restart or input disconnect. With no follow-up report a deferred hold can remain active until keyboard activity. `scripts/dictation/check-agent-keys` simulates these cases. Whether this receiver sends a distinct second all-up is unresolved: look for `HP follow-up` after `HP all-up` in the helper journal. Never infer a second signal from timing alone.

Voice retries a broken recorder up to three consecutive times before fresh data. Missing audio during disconnect cannot be reconstructed. Draft failures skip one preview. Final decoding retries once. The in-memory delivery queue preserves order and event IDs across transient failures and retries on subsequent worker ticks or flushes. Terminal failure during finish shows an error. There is no persistent outbox.

Parakeet can generate words from short synthetic noise. David wants the original audio passed to recognition without extra padding. An unexpected phrase is not sufficient evidence of what was spoken.
