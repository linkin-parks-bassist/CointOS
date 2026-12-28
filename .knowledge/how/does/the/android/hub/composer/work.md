---
status: green
revised_at: "2026-12-28T04:29:01+00:00"
---

On Android, use the Send button and a multiline IME. Incoming messages and send echoes keep the timeline pinned within 56 dp of the bottom. Scrolling into history preserves the visible message and reveals a jump button with the unseen count.

Tap the microphone to use on-device recognition when available on Android 12+. Hold it to choose Parakeet. Without an on-device recognizer, tapping opens the choice directly. Other Android system providers need one-use confirmation because they may ignore the offline preference.

Use Parakeet records up to 60 seconds in memory. Tap stop to upload early. The selected server receives 16 kHz mono signed little-endian PCM16 over paired POST dictate, wraps it in a temporary WAV and calls cointos.telegram_voice.transcribe_audio via the local dictation socket. The controller deletes the WAV after transcription. Both recognition paths append to the current unsent draft.
