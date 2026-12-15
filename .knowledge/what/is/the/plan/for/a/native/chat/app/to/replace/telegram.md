---
status: green
revised_at: "2026-12-15T10:31:07+00:00"
---

David's vision (2026-12-15, Telegram msgs 1133, 1144, 1146, 1147), early-stage and not fully thought out; agents are expected to help develop it.

Replace Telegram as David's client with a native-feeling app on his phone, plus a desktop equivalent. Likely route: a lightweight web app packaged as a native Android app. It incorporates the handy parts of the existing dashboard. It may run parallel to Telegram for a while.

Requirements as stated:
- Works purely over Tailscale; no open internet exposure.
- End-to-end encryption.
- Every agent directly talk-to-able: persistents and ephemera, with a ChatGPT-app / agent-TUI-like chat interface.
- Tree-shaped navigation: top level shows persistent agents, branching to their owned ephemera, recursively for children.
- Dashboard view of everything going on: the hard-earned graphs, system status, and a good presentation of scheduled events.
- One opaque, uniform messaging system underneath: David's chats, agent-to-agent messages, and any frontend all ride the same comms abstraction; the app is just one frontend plugged in alongside Telegram. Full Telegram unification may be a headache — design for it, do not force it.
- Android notifications for incoming agent messages/events.

No copyright constraints apply here; full hosted models are fair game for this work. This is a future direction, not a committed spec yet: turn it into a design and phased plan in this tree before implementation.

Blocker: Not designed yet: E2EE key model over Tailscale, transport (existing HTTP APIs vs websocket/streaming), phone-host auth pairing, ephemera transcript streaming, packaging choice (TWA/PWA/APK wrapper), and the Android notification path under tailscale-only connectivity.

Next check: Design doc in progress by dispatched coordinator (2026-12-15 evening); review its design leaf when delivered.
