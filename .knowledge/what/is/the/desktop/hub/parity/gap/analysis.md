---
status: green
revised_at: "2027-01-02T13:19:44+00:00"
---

Use the [[what/is/the/cointos/desktop/hub/design.md]] phone layout as the desktop interaction model. Each row compares Android (`android/app/src/main/java/org/cointos/hub/`), GTK (`cointos/hub.py`) and local web (`cointos/`). The last column gives the native target.

| Area | Phone | GTK | Web advantage | Desktop gap |
|---|---|---|---|---|
| Mail/chat | Cached threads, quoted replies, files and dictation (`ConversationCache.kt`, `Conversation.kt`) | Live text bubbles show attachment counts and direct readers to web | Older messages, upload and dictation (`chat.html`) | Page cached history and support replies, media and voice without leaving Chat. |
| Agent tabs | Chat → Transcript → Overview → Calendar (`AgentPage.kt`) | Home directory of persistent agents hiding temporary and archived jobs, with Chat, Transcript, Overview and Calendar tabs and keyboard-focusable StackSwitcher | Agent details and upcoming runs (`dashboard.py`), direct transcript links (`chat.html`) | Verify keyboard traversal across all four pages and agent switching. |
| Transcript | Paged, following timeline with expandable calls and incremental text (`Conversation.kt`, `TuiTranscript.kt`, `TailAppend.kt`) | Native Gofer timeline with partial output, tool expansion, paged scrollback and shared chat composer | Gofer-style reasoning, tool output and Live toggle (`transcript.html`) | Compare Markdown coverage and live rendering against Gofer and Android. See [[how/do/live/transcript/pages/work.md]]. |
| Working Now | Directory status, live rates and gauges (`Directory.kt`, `Dashboard.kt`) | Home tiles show GPU, RAM and decode from the snapshot; sidebar rows show phase, active children and refreshing context | Live per-agent activity, transcripts links and runtime totals (`dashboard.py`) | Stream activity alongside rates and let each row open its transcript. |
| Controls | Agent settings, delegation, scheduler and approvals (`Controls.kt`, `Approvals.kt`) | Overview shows context, model, state, active children, Resume/Pause/Stop and confirmed Delete; streaming Activity remains pending | Start, pause, resume, stop, bulk actions, console, authentication and scheduler edits (`dashboard.py`) | Expose orientation, backend, schedule, delegation, approval and bulk controls natively. |
| Notifications | Background alerts open sender Chat (`MessageJob.kt`) | No desktop alerts | Hidden-tab unread count and browser notifications (`chat.html`) | Add opt-in background alerts with unread counts and direct thread activation. |

See [[what/is/the/desktop/hub/implementation/plan.md]] for sequencing.
