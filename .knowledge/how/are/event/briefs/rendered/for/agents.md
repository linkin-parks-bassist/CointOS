---
status: green
revised_at: "2026-12-30T23:41:54+00:00"
---

Each live inbox connection and managed history window starts with a full header. For a stream with `burst_seconds` enabled, consecutive events of the same stream, type, publisher and recording show only the body while each occurrence gap stays below the threshold. A flagged event keeps its header and ends the burst. A different event, missing or reversed time, or a reconnect resets it. The archive and individual event lookups stay complete. See `context.Burst`, `context.packet` and the SSE inbox in `service.py`.

System voice briefs use `[#42 2026-11-25T20:46:40+11:00] User (via voice transcription): turn left`. Every managed, Codex and OpenCode header shows the sequence and original occurrence time with local date, seconds and UTC offset. Missing or invalid clocks display `time-unknown`. Pass `read_event(id=42)` for the full record including the original ID. String IDs still work. Reads require the caller’s own or delegated archive. Telegram briefs retain message IDs and reply context within `event_history.max_event_chars` (default 8192). Stream setting `truncate: false` bypasses the character limit and the short outbound Telegram preview in both managed packets and interactive SSE briefs. System voice defaults to this setting. The body still uses the readable event renderer. History and retries omit preparation clocks and archive paths.

`context.brief` and `event_display.py` render readable fields, preserve paragraphs and label voice fragments. Job lifecycle events show the transition and job results show the report once, with a name and title when available. Full stream and type identifiers, execution IDs and runtime metadata remain in the archive. Interactive inbox SSE clients request `brief=1` for the same rendering. The display field stays out of archived JSON.
