---
status: green
revised_at: "2026-12-28T16:32:57+00:00"
---

On Android, press Enter or tap Send to submit a message. The editor grows to four lines while its scoped input interceptor clears TYPE_TEXT_FLAG_MULTI_LINE so the keyboard sees a single-line field with the Send action. The composer requests normal text with sentence capitalization and autocorrection enabled. Whether suggestions appear or corrections take effect depends on the keyboard and its settings. Incoming messages and send echoes keep the timeline pinned within 56 dp of the bottom. Scrolling into history preserves the visible message and reveals a jump button with the unseen count.

Swipe right to select a message by event ID. The chip shows the sender and preview. Its X cancels the reply without changing text or attachments. POST messages sends the unchanged body alongside `reply_to`. The controller resolves the original in this thread across pages, so the recipient sees the sender and snippet. History and live updates return `reply_preview`, which Android caches with the reference.

Send hands the text, attachment and reply target to Hub.send immediately so typing can continue while the request is pending. Echo IME edits without clearing the next draft on acknowledgement. Restore a failed submission only when the draft has no text, attachment or reply target. Otherwise offer Retry until a new send replaces it. Changing targets requires a fresh send ID. To check Gboard, type a partial word during a delayed local send and compare dumpsys input_method mCursorCandStart/End across the echo. The range must survive with mInputShown=true.

With Android microphone permission granted, pressing the mic starts recording immediately. Release to send the transcript with the current draft through Hub.send. Slide down to discard or up to lock, then use the check mark to send a locked recording. A permission grant never starts recording after the finger lifts.

The recorder writes 16 kHz mono signed little-endian PCM16 to a private temporary file until release or explicit finish. Paired POST dictate streams that file into a temporary WAV on the selected server with a 30-minute upload ceiling. The local dictation socket has 120 seconds to transcribe, while the phone allows 150 seconds for the response. Both sides delete their temporary files after the request. Empty transcripts and recording errors leave the draft unsent.
