---
status: green
revised_at: "2027-01-02T13:19:44+00:00"
---

The clients share [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] for operator conversations. Their other capabilities depend on the route and its authority.

## Desktop and browser

- **GTK4** (cointos/hub.py) reads /dashboard/data?fresh=1 for the structured Home view, agent Overview pages, Calendar schedules and live GPU/RAM/decode tiles; it loads /dashboard/chat/agents for the searchable persistent-agent directory and streams the selected text conversation. Home and the sidebar show only non-temporary, non-archived agents. Each selected agent has Chat, Transcript, Overview and Calendar tabs; Overview can send Resume/Pause/Stop and confirmed Delete through /dashboard/identities/ID/ACTION. Its native Transcript tab follows [[how/do/live/transcript/pages/work.md]] while sharing the Chat composer. Snapshot sections remain available when chat access fails. See [[how/to/install/the/desktop/hub.md]].
- **Browser chat** (cointos/chat.html) supports attachments, history paging and live conversations. The owner HTTPS preview exposes a limited overview with identity phases and upcoming schedule fields. It does not expose the local dashboard’s controls or the paired settings interface directly.
- **Local web dashboard** (cointos/dashboard.py) uses /dashboard/data and /dashboard/stream for operational views. It exposes agent controls under dashboard identity routes and scheduler changes under /dashboard/scheduler subject to local authorization. [[what/does/the/cointos/dashboard/show.md]] covers telemetry. Working Now and local Chat link to [[how/do/live/transcript/pages/work.md]].

## Android paired routes

The configured Tailscale owner is the operator authority. The encrypted channel trusts the host’s TLS terminator. Hiding controls in browser chat does not restrict an owner who uses the paired protocol. See [[how/to/pair/the/android/hub.md]].

cointos/service.py dispatches these logical routes inside /dashboard/chat/paired:

- overview adds job, model and context data to the schedule and phase projection. transcript pages execution history separately from chat. inbox feeds [[how/does/the/android/hub/background/message/notification/work.md]].
- rates streams scheduler transitions for the phone’s throughput plots. The phone smooths the series locally and polls `gauges` for hardware readings. The separate metrics route returns a snapshot rather than driving live animation.
- authenticate handles sudo review. settings delegates changes through cointos/hub_settings.py. Identities and jobs support lifecycle controls and revision-checked orientation edits. Persistent agents also support delegation, schedule pause/resume, self-wake configuration, backend changes and local admission settings.
- scheduler exposes queue, memory, priority and limit data. Its write path uses cointos/telemetry.py, which accepts only generation batch (chunk_tokens), read batch (read_chunk_tokens) and time slice (slice_seconds).
