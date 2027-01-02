---
status: green
revised_at: "2027-01-02T06:39:09+00:00"
---

Use the [[what/is/the/cointos/desktop/hub/design.md]] phone layout as the desktop interaction model. Each row compares Android (`android/app/src/main/java/org/cointos/hub/`), GTK (`cointos/hub.py`) and local web (`cointos/`). The last column gives the native target.

| Area | Phone | GTK | Web advantage | Desktop gap |
|---|---|---|---|---|
| Mail/chat | Cached threads, quoted replies, files and dictation (`ConversationCache.kt`, `Conversation.kt`) | Live text bubbles show attachment counts and direct readers to web | Older messages, upload and dictation (`chat.html`) | Page cached history and support replies, media and voice without leaving Chat. |
| Agent tabs | Chat → Transcript → Overview → Calendar (`AgentPage.kt`) | Searchable tree opens Chat beside a global Overview option | Agent details and upcoming runs (`dashboard.py`), direct transcript links (`chat.html`) | Keep the tree as a sidebar with four keyboard-accessible pages per agent. |
| Transcript | Paged, following timeline with expandable calls and incremental text (`Conversation.kt`, `TuiTranscript.kt`, `TailAppend.kt`) | No transcript | Gofer-style reasoning, tool output and Live toggle (`transcript.html`) | Embed a live Gofer-style timeline with partial turns, Markdown, expandable tools and scrollback that pauses following. Accept typing in place where input is supported. A browser link or static log cannot substitute. See [[how/do/live/transcript/pages/work.md]]. |
| Working Now | Directory status, live rates and gauges (`Directory.kt`, `Dashboard.kt`) | Manual GPU and phase snapshot | Live per-agent activity, transcript links and runtime totals (`dashboard.py`) | Stream activity alongside rates and let each row open its transcript. |
| Controls | Agent settings, delegation, scheduler and approvals (`Controls.kt`, `Approvals.kt`) | Read-only operational overview | Start, pause, resume, stop, bulk actions, console, authentication and scheduler edits (`dashboard.py`) | Expose authorized actions and their outcomes natively. |
| Notifications | Background alerts open sender Chat (`MessageJob.kt`) | No desktop alerts | Hidden-tab unread count and browser notifications (`chat.html`) | Add opt-in background alerts with unread counts and direct thread activation. |

See [[what/is/the/desktop/hub/implementation/plan.md]] for sequencing.
