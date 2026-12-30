# Hosted transcript: daemon to terminal log

The Hub now reads running turns and renders a compact log. Tap the amber tool line for inputs, outputs and errors. **Raw** pauses the viewer and shows each loaded CointOS record, including timestamps, empty parts, event envelopes and unformatted payloads. **Log** returns to the terminal. No phone deployment, service restart, ADB access or version change was performed.

[Default](compact.png) · [Expanded](expanded.png) · [Markdown](markdown.png)

## Where content disappeared

On baseline `3ef7bcd3`, the scheduler’s `service.py:2644–2655` read `experimental/session/:id/export`. I bracketed that read with two identical native `session/:id/message` reads on this live scheduler-hosted `openai/gpt-6.3-astra` ephemeral. The export equalled the first 18 of 19 chronological messages exactly. The running assistant was missing, including its shell input. [Per-part inventory](parts.txt) records all fields by size, type and equality, not private payloads. The 15 completed calls contributed 16 text blocks, all present inside output rows. Both incoming texts and the completed assistant text reached the rows verbatim. No live error occurred, so the last entry is a labeled synthetic error control.

* `cointos_scheduler/client.py:135–158` previously admitted only text and reasoning SSE. `cointos/transcript_tail.py:25–38` could create `parts` alongside `content`, which `transcript_cli.py:70–98` preferred over existing content. The overlay now updates the matching part instead. The observed tool events split name, input and result across started, called and success events. A racing tool event therefore invalidates a read once rather than reconstructing tool state from fragments.
* Android did not read native SSE directly. `cointos/chat.py:173–179,181–226` paged 30 messages, flattened JSON keys and containers through `readable`, and ignored unknown parts and message-level errors. `AgentPage.kt:151` selected `Conversation.kt:155–245`, which polled those rows. `TuiTranscript.kt:93–132` grouped tool details behind disclosure, skipped blank thoughts but kept standalone role timestamps. That explains the bare assistant rows. Only actual reasoning text can be displayed.

## Current boundary

`AgentPage.kt` selects `Conversation.kt` → encrypted `transcript?to=…&full=1` → `cointos/service.py:4667–4669` → `chat.py:181–208` → scheduler `transcript?live=1`. `cointos_scheduler/service.py:2644–2667` selects `worker.viewer_messages` (`worker.py:594–612`), which walks the daemon’s ascending message pages. Subsequent native requests pass the cursor instead of combining it with order. Older clients retain their original routes and the Hub can still read old label rows.

The **scheduler client** owns the `transcript_page` adapter in `cointos_scheduler/transcript.py`. `cointos.transcript.v1` exposes execution, total, cursor (earlier turn count), and ordered messages with role, timestamp and parts. Kinds are text, reasoning, tool-call, tool-output, error and file. The adapter serializes structured payloads as JSON text to preserve keys and large integers. `display` supplies optional text blocks for Markdown while Raw retains the original payload. `TuiTranscript.kt` and `TerminalMarkdown.kt` have no dependency on native session endpoints. Formatting supports heading sizes, emphasis, nested list indentation, code spans, fenced blocks and horizontally scrollable tables; it is not a full CommonMark implementation.

Remaining engine details: the scheduler HTTP snapshot still carries native messages internally, so the controller’s legacy unwrap and ephemeral SSE overlay still know native message IDs, content arrays and event names. Tool names, statuses, literal tool payloads and unknown display part data can reflect the originating engine. The Hub does not interpret native tool state or provider credentials. Raw means the CointOS display record, not private provider metadata. Existing diagnostic snapshots and older controllers can only show what was retained.

## Same-session check

[Comparison by turn](comparison.txt) uses a later snapshot of the same ephemeral. A read-only connection to its existing `data/opencode/opencode.db` selected `session_message` by session and sequence, then `session_part` by message and ordinal. All 98 IDs matched the daemon endpoint in order (seven messages per native page to exercise cursor handling). I passed that snapshot through the actual `chat.transcript` handler with the runtime transport and identity lookup substituted, then piped four pages to the compiled Android `transcriptBlocks`, `visibleLines` with all calls expanded, and `rawLines`. This check used the worktree before the unrelated Overview rebase. No transcript body was written to the report.

All 88 inputs matched, including the running tool. All 87 completed output payloads matched after reassembling chunks and comparing text blocks. The 11 user/synthetic bodies and three assistant texts matched before Markdown styling. The compiled raw view reconstructed every CointOS message with JSON value equality. All 71 reasoning parts already had empty text **on disk**. Neither the daemon nor export provided a readable rationale. The compact log skips them while Raw preserves their existence. The Robolectric frames use synthetic content to show supplied reasoning and errors, not a live phone session.

## Evidence and gate

[Pixel samples](palette.txt) from [the expanded frame](expanded.png), reproducible with [palette.py](palette.py), identify exact glyph-interior pixels in separate row bands. Against the measured backgrounds, contrast ranges from 6.20:1 to 13.77:1. User `#FFB1B5`, assistant `#FFF5EF`, event `#9EE77A`, reasoning `#B5A8C5`, tool `#FFCC80`, output `#92D7E7`, status `#B0BCFF`, error `#FF8475`.

[34 Python tests](python.log) cover paired routes, tool races, live cursor paging, selection and scheduler lifecycle. The final foreground command from `android/` used JDK 21.0.13.1, `ANDROID_HOME=$HOME/Android/Sdk`, `HUB_MOTION_FRAMES=$PWD/.gate-frames` and `./gradlew --offline --no-daemon clean assembleDebug testDebugUnitTest`. Android tree `3d16400db039d77d398950fc34beae3f0338d574`: **181 tests across 41 suites, zero failures, errors or skips**. All [XMLs](xml/) match Gradle by name and bytes. [Log](gate.log) · [Exit](gate.exit).
