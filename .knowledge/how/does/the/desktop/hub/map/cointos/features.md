---
status: green
revised_at: "2027-01-02T14:50:57+00:00"
---

All Hub clients share [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] for operator conversations. Capabilities depend on the transport route and its authority.

## Compose Hub (Desktop loopback and Android paired)

Both Android (`:app`) and Linux Desktop (`:desktop`) use `android/shared/` against `/dashboard/chat/*`:

- **Linux Desktop** connects by default to loopback `http://127.0.0.1:4222` (or an explicit HTTPS server URL). On authorized loopback requests (`dashboard_local_controls` or dashboard session), `cointos/service.py` exposes `agents`, `overview` (with job, model and context data), `messages`, `stream`, `attachments`, `dictate` (including `?live=`), `rates` (SSE `text/event-stream` over `dashboard.chart_frames`), `status`, `gauges`, `transcript`, `inbox` and `station`. See [[how/to/install/the/desktop/hub.md]].
- **Android** carries those same logical routes inside the encrypted `/dashboard/chat/paired` channel over Tailscale Serve, where the configured Tailscale owner is the operator authority. See [[how/to/pair/the/android/hub.md]].
- Both trusted routes additionally expose `inbox` (multi-agent background alerts filtered by active interaction station via [[how/do/notifications/route/by/the/user/s/active/interaction/station.md]]) and `station` (read or claim the active station). Paired routes additionally expose `authenticate` (sudo review), `settings` (via `cointos/hub_settings.py` for lifecycle controls, revision-checked orientation edits, delegation, schedules, self-wake, backend and local admission) and `scheduler` (via `cointos/telemetry.py` for `chunk_tokens`, `read_chunk_tokens` and `slice_seconds`).

## Browser clients

- **Browser chat** (`cointos/chat.html`) supports attachments, history paging and live conversations. The un-paired owner HTTPS preview exposes only a minimal overview with identity phases and upcoming schedule fields.
- **Local web dashboard** (`cointos/dashboard.py`) uses `/dashboard/data` and `/dashboard/stream` for operational views, agent controls and scheduler changes under local authorization. [[what/does/the/cointos/dashboard/show.md]] covers telemetry.
