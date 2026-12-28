---
status: green
revised_at: "2026-12-28T16:04:41+00:00"
---

On Android, use the Send button and a multiline IME. Incoming messages and send echoes keep the timeline pinned within 56 dp of the bottom. Scrolling into history preserves the visible message and reveals a jump button with the unseen count.

Send hands the text and attachment to Hub.send immediately so the editable field can accept the next word while the request is pending. Always echo IME edits. An acknowledgement never clears the next draft. On failure, restore the submission if the editor is empty. Otherwise offer a separate Retry for the previous submission until a new send replaces it. To check Gboard, type a partial word during a delayed local send and compare dumpsys input_method mCursorCandStart/End across the echo. The range must survive with mInputShown=true.

With Android microphone permission granted, pressing the mic starts recording immediately. Release to send the transcript with the current draft through Hub.send. Slide down to discard or up to lock, then use the check mark to send a locked recording. A permission grant never starts recording after the finger lifts.

The phone buffers up to 60 seconds in memory and waits for release or explicit finish before uploading 16 kHz mono signed little-endian PCM16 over paired POST dictate. The selected server wraps it in a temporary WAV and calls cointos.telegram_voice.transcribe_audio via the local dictation socket. The controller deletes the WAV after transcription. Empty transcripts and recording errors leave the draft unsent.
