---
status: green
revised_at: "2027-01-02T14:21:31+00:00"
---

Ctrl+Pause holds and Ctrl+Scroll Lock toggles for the focused terminal. Both hold and toggle pin one recipient when recording starts: the target is resolved once and stays fixed for the whole session, even if focus moves to another window, until dictation stops and a new session resolves the now-focused window. Shift versions do nothing. Ctrl+Left Alt with A (Amateur), W (Professional) or Q (Personal) holds direct speech. Add Shift to toggle. GNOME reserves those six chords via `scripts/dictation/install-agent-keys` with `/usr/bin/true` so they stay out of applications. The root input helper routes the actual press and release. `scripts/dictation/check-agent-keys` simulates the chords. Bare keys retain ordinary [[global:how/to/dictate/with/speech/to/text.md]]. The user daemon patch is installed with a `dictate.service` drop-in adding this checkout to PYTHONPATH. The installed root helper matches `scripts/dictation/dictate-hotkeyd`.

![[how/does/desktop/voice/focus/resolve/recipients.md]]

![[how/does/the/desktop/voice/indicator/work.md]]

The dot follows packet RMS. Silero detects speech independently in 512-sample frames at 16 kHz, with threshold 0.35, 64 ms minimum speech and 100 ms minimum silence. One second without detected speech or stopping capture triggers final correction. At 28 seconds the decoder rotates at a low-energy point within the last two seconds and carries unsent words forward without triggering an event. Only final corrections enter messages. Both modes send punctuated finals after one second of quiet and any remaining words after eight. Resumed speech cancels the fallback. Stop drains fragments. Voice preserves recognizer casing.

Desktop and Android speech share the Hub inbox. The desktop recorder uses its stable voice.<hash> subscription as a pinned address. For authenticated POST /events speech_<id> words with a recording ID, service._desktop_speech validates that binding before calling _hub_send instead of publishing raw words. The recipient is the execution when present, otherwise the identity. Hub resolves job successors. Stop drains pending words without disabling the binding.

The only new event is agent.messages / message.sent from mailbox:dashboard-chat with payload {to, text, reply_via: "mailbox:dashboard-chat", dictated: true, recording}. The recording is a per-capture token, not audio. The same speech ID replays the Hub receipt. If a pre-upgrade words event already committed, its matching retry returns that event instead. Addressed inbox delivery, history, reply tracking and escalation follow ordinary Hub rules. [[how/are/event/briefs/rendered/for/agents.md]] owns fragment display.

External sessions can answer in the Hub thread with `send_message` to `mailbox:dashboard-chat` and the incoming event ID as `reply_to`. The Hub validates that the referenced message belongs to the sender’s thread. External replies support text only.

Neither voice hold nor toggle has a software duration limit. Stop explicitly with the same toggle. Ordinary releases stop immediately. For the HP receiver’s ambiguous minute-long all-up, see [[how/to/diagnose/voice/dictation/cutoffs.md]]. The rolling audio buffer holds 30 seconds with separate in-memory queued phrase copies. Drafts bypass clipboard and history files. Published speech persists in events, archives and potentially native conversation storage. Shared user permissions alone do not isolate these records from other processes under the same account.

See [[how/to/verify/voice/dictation/and/storage/isolation/without/live/speech.md]] for repeatable control, recognition, indicator and archive checks.
