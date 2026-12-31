---
status: green
revised_at: "2026-12-31T12:47:49+00:00"
---

The message field uses 4 dp horizontal and 12 dp vertical padding. Attach and Voice retain 48 dp targets while Send measures 52 dp.

![[how/does/android/hub/keyboard/input/work.md]]

The composer keeps its outer border without a Material underline in any focus state. Drag right to reveal the quote above the typing row inside the composer. The bubble resists as it moves. Release at 64 dp to attach the reply by event ID. Otherwise the quote springs closed without changing the draft. Send stays vertically centred on the typing row as it grows, including the attachment but excluding the quote. The draft retains the first image reference even after the original leaves the timeline. Hub loads a 40 dp thumbnail off the UI thread through the file viewer’s paired attachment cache. An unavailable image leaves the text visible. Its X cancels the reply without changing text or attachments. POST messages sends the unchanged body alongside `reply_to`. The controller resolves the original in this thread across pages, so the recipient sees the sender and snippet. History and live updates return `reply_preview`, which Android caches with the reference.

Send hands the text, attachment and reply target to Hub.send immediately so typing can continue while the request is pending. Echo IME edits without clearing the next draft on acknowledgement. Restore a failed submission only when the draft has no text, attachment or reply target. Otherwise offer Retry until a new send replaces it. Changing targets requires a fresh send ID. A highlighted keyboard suggestion is not a committed edit. Use Space or pick the suggestion to apply it before tapping Send.

Hold the mic to record with permission; a late grant never starts capture. The mic turns red in place, with nothing floating above the input. Release to stop and send, or slide up 90 dp to lock and tap the mic to stop and send. Sliding left 70 dp before locking discards uncommitted speech without retracting earlier messages. Speech previews leave typing editable. A pause of about 1.3 s sends a phrase without stopping capture. Blank results preserve the draft.

Hub.queueVoice takes the draft, attachments and reply for the first phrase. VoiceDrafts stores submissions with `dictated: true` in private SharedPreferences by server origin. History and the thread cache preserve the flag so sent bubbles show a mic. Typed messages omit it. One coroutine per recipient retries in order with stable IDs until acknowledged, including after reopening the app. [[what/are/the/hub/voice/recording/limits.md]] owns capture and replay.

[[how/should/voice/dictation/reach/agents.md]] uses the same addressed message path. Desktop finals appear as the user's dictated bubbles in the selected thread without passing through the phone's draft queue.
