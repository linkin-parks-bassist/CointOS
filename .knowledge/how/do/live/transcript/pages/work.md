---
status: green
revised_at: "2027-01-02T13:41:58+00:00"
---

Open Transcript from the Compose Hub pager (Android and Linux Desktop) or from the loopback dashboard’s Working Now or Chat links (`/dashboard/transcript?to=ID`). Both page backwards by 30 messages. Serial tail reads restart after 500 ms unless a chat message wakes Hub earlier. Scroll up to pause. Tap the circular down arrow to resume in Hub or use Live in the browser.

Compose Hub requests `full=1` on `/dashboard/chat/transcript` (over the encrypted paired channel on Android or authorized loopback HTTP on Desktop). `cointos/chat.py` requests the scheduler’s live transcript and calls its public `client.transcript_page` adapter. `cointos_scheduler/worker.py` pages chronological session messages, including running calls, while `cointos_scheduler/transcript.py` translates the selected page into `cointos.transcript.v1`. The response carries execution, total, cursor (number of earlier turns), and messages with role, UTC timestamp and ordered parts (`text`, `reasoning`, `tool-call`, `tool-output`, `error`, `file`). Structured payloads travel as JSON text so client number parsing cannot change them. Plain text output blocks can supply `display` strings. A short-lived subscription overlays unfinished text and reasoning without writing diagnostic logs. A tool event during a full read triggers one refresh from the daemon rather than reconstructing a call from individual deltas.

Compose Hub renders a flat monospace Gofer timeline on `#0d1117`. Blue “you” rails distinguish user input from unlabelled assistant Markdown. `TerminalMarkdown.kt` styles headings, lists, quotes, honey paths, code and tables. Click or tap italic reasoning at its dashed gutter to fold it. Tool summaries use reported states (⟳ running, ✓ success, ✗ failure), cyan shell commands and muted previews of up to four wrapped lines (six for shell); click or tap to expand fields. `TuiTranscript.kt` strips event transport headers while retaining nested paths and one-based batch indices for complete JSON bodies. `TailAppend.kt` reveals growing assistant text or reasoning in up to nine local steps spaced 48 ms apart.

Older paired clients still receive label rows, and Hub accepts those rows from older controllers.

The local browser page is `cointos/transcript.html`, which renders normalized parts from `/dashboard/transcript/data` in Gofer timeline style (native-harness `4de89fd2`, `harness/tui.c`). Run `node tests/cointos/transcript_browser.cjs` with Node Playwright and Chromium for the isolated browser fixture.
