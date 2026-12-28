---
status: green
revised_at: "2026-12-28T03:46:21+00:00"
---

Use `journalctl --user -u dictate.service` for voice stop reasons and elapsed seconds (release received, toggle off, other command, premature capture end or worker exception). From 20 December 2026 12:39 to 22 December 13:05 AEDT the daemon logged 21 releases (longest hold 60.92 s) and seven toggle-offs (longest 347.53 s). The 600.3 s toggle on 18 December logged “capture ended”. Stop reasons cannot establish physical intent or recipient.

For a draft stuck during quiet, look for `voice: pause finalized` in the user journal. It distinguishes empty recognition, waiting for punctuation, deferred delivery and sent messages without logging the words. The two-second punctuation check uses the final word, which can differ from the draft. It strips closing quotes and brackets and accepts !, ? or a single period excluding common abbreviations. Continued quiet queues an eight-second flush behind that decode, logged as `voice: eight-second pause` when words remain. `scripts/dictation/check-controls` checks delivery before toggle-off after a recipient switch. The meter measures sound while Silero identifies speech. `scripts/dictation/check-controls` exercises the installed Silero and Parakeet with generated speech in silence and seeded noise, and verifies delivery before stop in an ongoing toggle.

Use `journalctl -u dictate-hotkeyd` to check the HP 03f0:5341 receiver during ordinary use. David declines a timed manual test. For agent holds only, `HPRelease` in `scripts/dictation/dictate-hotkeyd` checks for a 58–62 s release with Ctrl up at the same event timestamp and no active keys. The helper opens that keyboard interface’s hidraw node to check just the next report for eight zero bytes. Linux evdev normally suppresses duplicate releases. Logs give timing and the all-up classification without key contents.

The HP receiver can report all keys up while the chord is still held. At 14:37:50 AEDT on 28 December 2026 the helper logged all-up at 60.98 s while the daemon logged release at 61.03 s. The next report was nonempty 21.46 s later, so requiring a previous duplicate all-up misses this case.

Defer every matching release, including the first. The next keyboard report ends that hold, even if evdev suppresses a duplicate all-up. If the receiver omits the physical release or hidraw is unavailable, the daemon ends the deferred hold after 15 seconds of captured quiet. Silero speech resets that interval. A genuine simultaneous release in the same window can therefore leave capture open until another report or sustained quiet. Neither timing nor USB reports establish physical intent. Other releases stop normally. Run scripts/dictation/check-agent-keys and scripts/dictation/check-long-hold for isolated regression tests.

Voice retries a broken recorder up to three consecutive times before fresh data. Missing audio during disconnect cannot be reconstructed. Draft failures skip one preview. Final decoding retries once. The in-memory delivery queue preserves order and event IDs across transient failures and retries on subsequent worker ticks or flushes. Terminal failure during finish shows an error. There is no persistent outbox.

Parakeet can generate words from short synthetic noise. David wants the original audio passed to recognition without extra padding. An unexpected phrase is not sufficient evidence of what was spoken.
