---
status: green
revised_at: "2027-01-02T13:41:58+00:00"
---

Android (`:app`) and Linux Desktop (`:desktop`) share one Compose Multiplatform UI and state layer in `android/shared/src/commonMain/kotlin/org/cointos/hub/` under the [[what/is/the/cointos/desktop/hub/design.md]] interaction model. Each row compares the unified Compose Hub against local web (`cointos/`).

| Area | Compose Hub (Android & Desktop) | Local web (`cointos/`) | Remaining desktop polish |
|---|---|---|---|
| Mail/chat | Cached threads, quoted replies, file attachments, inline images and voice dictation (`ConversationCache.kt`, `Conversation.kt`, `DesktopSpeech.kt`) | Older messages, upload and dictation (`chat.html`) | Parity achieved; optional history paging |
| Agent tabs | Shared Chat → Transcript → Overview → Calendar (`AgentPage.kt`) | Agent details and upcoming runs (`dashboard.py`), direct transcript links (`chat.html`) | Parity achieved |
| Transcript | Paged, following Gofer timeline with expandable tool calls and incremental tail append (`TuiTranscript.kt`, `TailAppend.kt`) | Gofer timeline and Live toggle (`transcript.html`) | Parity achieved; see [[how/do/live/transcript/pages/work.md]] |
| Working Now | Directory status, live SSE throughput charts (`/dashboard/chat/rates`), live phases (`/status`) and hardware gauges (`/gauges`) | Live per-agent activity and runtime totals (`dashboard.py`) | Parity achieved on both HTTPS paired and loopback HTTP |
| Controls | Agent settings, delegation, scheduler and approvals (`Controls.kt`, `Approvals.kt`) | Start, pause, resume, stop, bulk actions, console, auth and scheduler edits (`dashboard.py`) | Expose loopback `/settings` and `/scheduler` routes when operator controls move off web dashboard |
| Notifications | Background alerts via `MessageJob.kt` (Android) and `notify-send` via `DesktopNotifications.kt` (Linux Desktop) | Hidden-tab unread count and browser notifications (`chat.html`) | Optional click-to-focus window activation |

See [[what/is/the/desktop/hub/implementation/plan.md]] for sequencing.
