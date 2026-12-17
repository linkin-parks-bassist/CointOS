---
status: green
revised_at: "2026-12-17T22:30:58+00:00"
---

Both hold and toggle pin one recipient at recording start. Ctrl+Pause holds for the focused GNOME Terminal and Ctrl+Scroll Lock toggles. Shift with the same two keys selects Cointelamateur directly. Bare keys retain ordinary [[global:how/to/dictate/with/speech/to/text.md]]. The mappings require the installed root helper to match `scripts/dictation/dictate-hotkeyd`. The user daemon patch is installed with a `dictate.service` drop-in adding this checkout to PYTHONPATH. The installed root helper matches the repository. Live speech delivery still needs verification.

`cointos/voice_focus.py` samples the active GNOME Terminal frame via AT-SPI at startup. It temporarily saves, marks and restores candidate foreground TTY titles using VTE escapes to match the frame without reading terminal text. Candidate identities come from registered persistent viewers, explicit Codex threads and the OpenCode active-session file. Standalone OpenCode registers a detached server. When it has no controlling terminal, resolve its direct parent only if both executables are the same OpenCode binary and the parent owns the foreground process group. Missing or ambiguous bindings fail visibly. Shared desktop threads without a dedicated terminal cannot be selected this way.

`cointos/voice.py` ensures a stable native inject stream and subscription per recipient. Each recording publishes only incremental words with a recording ID. Stop flushes the final words and leaves the subscription available to drain, since removing it cancels pending deliveries. The next target uses a different stream. External disconnect disables subscriptions. Voice mode bypasses keyboard output, clipboard and dictation editing commands. The daemon's ten-minute default recording limit applies.

Run `scripts/dictation/check-controls` for simulated daemon controls and `tests/cointos/test_voice.py` for subscription isolation, immediate SSE delivery and archive lookup.
