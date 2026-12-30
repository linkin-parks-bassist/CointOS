---
status: green
revised_at: "2026-12-30T18:52:34+00:00"
---

Open Transcript from the Android pager or from the loopback dashboard’s Working Now or Chat links (`/dashboard/transcript?to=ID`). Both page backwards by 30 messages. Serial tail reads restart after 500 ms unless a chat message wakes Android earlier. Scroll up to pause. Tap the circular down arrow to resume on Android or use Live in the browser.

Android requests `full=1` on its encrypted transcript route. `cointos/chat.py` requests the scheduler’s live transcript and calls its public `client.transcript_page` adapter. `cointos_scheduler/worker.py` pages chronological session messages, including running calls, while `cointos_scheduler/transcript.py` translates the selected page into `cointos.transcript.v1`. The response carries execution, total, cursor (number of earlier turns), and messages with role, UTC timestamp and ordered parts. Part kinds include text, reasoning, tool-call, tool-output, error and file. Structured payloads travel as JSON text so client number parsing cannot change them. Plain text output blocks can additionally supply `display` strings. A short-lived subscription overlays unfinished text and reasoning without writing diagnostic logs. A tool event during a full read triggers one refresh from the daemon rather than reconstructing a call from individual deltas.

Android’s TuiTranscript.kt keeps incoming event content without transport headers. Complete object and array bodies, including message.sent, display fields with nested paths and one-based batch indices. Partial JSON stays literal. Tap a one-line tool summary to see the call details. A spinner indicates execution, while a check or cross marks success or failure. Reasoning appears only when supplied. TerminalMarkdown.kt styles prose, lists, headings, code and tables. TailAppend.kt reveals growing assistant text or reasoning in up to nine local steps spaced 48 ms apart. A newer page supersedes the animation.

Older paired clients still receive label rows. New Android clients accept those rows from older controllers, which cannot supply the live contract. The browser keeps its authenticated data route with expandable tool fields and thoughts in cointos/transcript.html.
