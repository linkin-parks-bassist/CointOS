---
status: green
revised_at: "2026-12-28T16:15:48+00:00"
---

On Android, use the Send button and a multiline IME. Incoming messages and send echoes keep the timeline pinned within 56 dp of the bottom. Scrolling into history preserves the visible message and reveals a jump button with the unseen count.

Swipe right on a message to select its event ID as the reply target for this conversation. The chip above the composer shows the sender and a one-line preview. Its X removes only the target, so typing and attachments survive cancellation. POST messages carries the ID in `reply_to` alongside the unchanged message body. The controller resolves the original within the same thread, including earlier pages, so the recipient sees the sender and snippet. Chat history and live updates return `reply_preview` with the reference. Android caches both for offline display.

Send hands the text, attachment and reply target to Hub.send immediately so the editable field can accept the next word while the request is pending. Always echo IME edits. An acknowledgement never clears the next draft. On failure, restore the submission only if the new draft has no text, attachment or reply target. Otherwise offer a separate Retry for the previous submission until a new send replaces it. Changing the target requires a fresh send ID. To check Gboard, type a partial word during a delayed local send and compare dumpsys input_method mCursorCandStart/End across the echo. The range must survive with mInputShown=true.

Tap the microphone to use on-device recognition when available on Android 12+. Hold it to choose Parakeet. Without an on-device recognizer, tapping opens the choice directly. Other Android system providers need one-use confirmation because they may ignore the offline preference.

Use Parakeet records up to 60 seconds in memory. Tap stop to upload early. The selected server receives 16 kHz mono signed little-endian PCM16 over paired POST dictate, wraps it in a temporary WAV and calls cointos.telegram_voice.transcribe_audio via the local dictation socket. The controller deletes the WAV after transcription. Both recognition paths append to the current unsent draft.
