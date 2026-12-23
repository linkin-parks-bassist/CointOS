---
status: green
revised_at: "2026-12-23T12:50:52+00:00"
---

Open the CointOS service's loopback /dashboard for the live view. Its layout, attention rules, presentation rules and data projection:

![[what/does/the/cointos/dashboard/show.md]]

Scheduler chunk, prefill-batch, and time-slice controls use the public scheduler API; identity pause/resume/stop uses durable control intent, alongside dashboard modals for messaging, spawning ephemera, bulk pause/resume, model discovery, and native TUI viewers for identities and live jobs. Forms retain edits across refreshes, and failed refreshes keep the last snapshot with a visible stale header state. Payloads, prompts, and credentials are excluded. With dashboard_local_controls:true, loopback requests enable dashboard controls directly under same-origin POST checks without granting other admin routes; other profiles use the one-use ticket/cookie flow via cointos-dashboard --profile NAME, with no bearer-token form.

cointos-console --profile NAME tui --identity ID --popup opens the retained native OpenCode session. --job HANDLE selects an ephemeral job and follows its successor. Each persistent identity or job origin has one viewer: repeated opens focus or replace its owned wrapper; --if-closed leaves an existing window alone. monitor --popup uses the same ownership slot; monitor --once prints a snapshot. The terminal monitor requests the latest eight events and delivery counts. The profile monitor and attached viewer check database and WAL metadata before refreshing unchanged views.

A profile with viewer_profile:NAME opens missing viewers on runtime request.accepted/request.running events for both persistent agents and ephemera. Opening occurs at wake-up, not after completion. Existing windows are not focused by automatic opens. Desktop failures are visible in service_status and never stop agent execution.

Match CointOS's working viewer: launch plain gnome-terminal -- and inherit the normal user desktop/OpenCode settings plus the session password. Do not substitute xterm, fonts, colors, shell, geometry or isolated worker XDG settings. This preserves user terminal preferences and clipboard behavior. Viewer-only session.thinking:show, session.grouping:none and session.verbosity:high expose reasoning text rather than collapsed thought-count summaries, while preserving unrelated preferences. The reasoning setting alone does not expand exploration groups. David confirmed the expanded display is better. Further viewer verification in this pass must use source/CLI checks, not computer-use tools. The attachment follows native server and execution replacement in the same window; quitting only closes the client.

Opening a viewer creates no agent or model request. Browser receipts and command acknowledgements do not establish model interpretation or Telegram delivery. Verify the relevant native status and external receipt separately.

dashboard.py owns browser projection; telemetry.py owns numeric host and scheduler observations and scheduler forwarding; dashboard_session.py owns local-origin/control-session authorization; trial.py and viewer_window.py own automatic/singleton desktop launching; runtime viewer.py owns native attachment and viewer preferences. test_live_telemetry.py covers numeric whitelisting, concurrent aggregation, idle transitions and private canary exclusion. Generated tests cover singleton ownership, launch-failure rollback, wake routing, reconnect/quit and preference preservation. Deployment-specific evidence belongs to the profile migration owner.
