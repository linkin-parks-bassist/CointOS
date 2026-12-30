---
status: green
revised_at: "2026-12-30T13:53:54+00:00"
---

Open Transcript from the Android pager or from the loopback dashboard’s Working Now or Chat links (`/dashboard/transcript?to=ID`). Both page backwards by 30 messages. Serial tail reads restart after 500 ms unless a chat message wakes Android earlier. Scroll up to pause. Tap the circular down arrow to resume on Android or use Live in the browser.

Android requests `full=1` on its encrypted transcript route. `cointos/chat.py` requests the scheduler’s live transcript and calls its public `client.transcript_page` adapter. `cointos_scheduler/worker.py` pages the daemon’s chronological session messages, including running calls, while `cointos_scheduler/transcript.py` translates the selected page into `cointos.transcript.v1`. The response carries execution, total, cursor (number of earlier turns), and messages with role, UTC timestamp and ordered parts. Part kinds include text, reasoning, tool-call, tool-output, error and file. Structured payloads travel as lossless JSON text so client number parsing cannot change them. A short-lived subscription overlays unfinished text and reasoning without writing diagnostic logs. A tool event during a full read triggers one refresh from the daemon rather than reconstructing a call from individual deltas.

Android’s TuiTranscript.kt shows all tool fields inline and distinguishes reasoning from ordinary text. An empty reasoning part has an unavailable marker because some providers store no readable text. Empty assistant turns keep their pagination offsets but have no standalone label. Incoming CointOS briefs have event headings, occurrence times, available publisher and stream details, and labeled JSON fields. Assistant quotations and tool payloads remain literal. TailAppend.kt reveals growing assistant text or reasoning in up to nine local steps spaced 48 ms apart. Because Conversation.kt keeps the full page, a newer snapshot supersedes the animation.

Older paired clients still receive label rows. New Android clients also accept those rows from older controllers, which cannot supply the live contract. The browser keeps its authenticated data route with expandable tool fields and thoughts in cointos/transcript.html.
