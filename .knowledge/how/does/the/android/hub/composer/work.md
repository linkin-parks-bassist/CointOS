---
status: green
revised_at: "2026-12-28T16:25:05+00:00"
---

On Android, press Enter or tap Send to submit a message. The editor grows to four lines while its scoped input interceptor clears TYPE_TEXT_FLAG_MULTI_LINE so the keyboard sees a single-line field with the Send action. The composer requests normal text with sentence capitalization and autocorrection enabled. Whether suggestions appear or corrections take effect depends on the keyboard and its settings. Incoming messages and send echoes keep the timeline pinned within 56 dp of the bottom. Scrolling into history preserves the visible message and reveals a jump button with the unseen count.

Send hands the text and attachment to Hub.send immediately so the editable field can accept the next word while the request is pending. Always echo IME edits. An acknowledgement never clears the next draft. On failure, restore the submission if the editor is empty. Otherwise offer a separate Retry for the previous submission until a new send replaces it. To check Gboard, type a partial word during a delayed local send and compare dumpsys input_method mCursorCandStart/End across the echo. The range must survive with mInputShown=true.

Tap the microphone to use on-device recognition when available on Android 12+. Hold it to choose Parakeet. Without an on-device recognizer, tapping opens the choice directly. Other Android system providers need one-use confirmation because they may ignore the offline preference.

Use Parakeet records up to 60 seconds in memory. Tap stop to upload early. The selected server receives 16 kHz mono signed little-endian PCM16 over paired POST dictate, wraps it in a temporary WAV and calls cointos.telegram_voice.transcribe_audio via the local dictation socket. The controller deletes the WAV after transcription. Both recognition paths append to the current unsent draft.
