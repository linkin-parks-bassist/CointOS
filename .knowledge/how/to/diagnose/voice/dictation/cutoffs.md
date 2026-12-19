---
status: green
revised_at: "2026-12-19T02:59:35+00:00"
---

Use `journalctl --user -u dictate.service` for normal sessions. Voice stop messages distinguish release received, toggle off, other stop command, premature capture end and worker exceptions. They report elapsed time without transcript or key contents. A release received is what the helper reported, not proof of a physical release. The HP receiver can report release near a minute. The cause of David’s latest cutoff remains unresolved because the prior daemon lacked stop diagnostics. Check the next naturally occurring cutoff against the journal. David declines an 80-second manual test. Don't guess from elapsed time: ignoring a release has left the microphone live after he let go.

Voice retries a broken recorder up to three consecutive times before fresh data. Missing audio during disconnect cannot be reconstructed. Draft failures skip one preview. Final decoding retries once. The in-memory delivery queue preserves order and event IDs across transient failures and retries on subsequent worker ticks or flushes. Terminal failure during finish shows an error. There is no persistent outbox.

Parakeet can generate words from short noise. `Engine.voice_final` pads subsecond clips to two seconds when fewer than four 20 ms frames exceed RMS 0.004. Local synthetic checks with 20, 80, 200 and 500 ms silence and seeded noise with a click produced empty text after padding. This cannot establish the origin of a particular reported phrase without its audio.
