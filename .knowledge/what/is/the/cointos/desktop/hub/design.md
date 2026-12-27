---
status: green
revised_at: "2026-12-27T23:35:53+00:00"
---

Native Android is the primary CointOS hub. Build it in Kotlin with Jetpack Compose. David should be able to trace a failed timer to a nested job, ask what happened and return to the schedule without losing his draft. The GTK4 prototype remains optional. Keep Telegram, the browser preview and the local dashboard usable in parallel.

## Phone navigation

Overview shows upcoming schedules in device time and an agent tree with persistent identities, recursive jobs and folded archived work. Separate observed execution from desired state and distinguish a missing schedule feed from an empty one. Aim to show the next run, owner, recurrence and last result for each schedule. Add activity graphs and health with links to the relevant work.

Tap a row to open a conversation. Show the stable address, parent chain, holds and successor warnings. Pin a multiline composer above the IME and preserve drafts by address. Back restores the outline and scroll position. On wide screens allow a list beside the thread. Use a fixed dark Material 3 palette with tabular figures, large-text support, accessible controls and status descriptions independent of color. Agents opens first. Dashboard groups the two live rates on a common time axis with separate scales, followed by hardware gauges and schedules. Follow [[how/does/the/dashboard/smooth/live/decode/throughput/in/the/page.md]] for display motion; the Android metrics projection supplies phase-gated aggregate readings at the phone’s polling cadence.

Use Material 3 icons, layout and typography in place of redundant visible instructions. Give header actions tooltips and spoken names. Use a status dot for active agents, chevrons for disclosure and standalone filter chips. Keep exact phases accessible, including observed and desired values. Direct chat bubbles convey direction through placement, while other routes need explicit names. Preserve errors, diagnostic results and delivery uncertainty.

## Trust and delivery

Follow [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] and [[how/does/the/desktop/hub/chat/work.md]]. CointOS owns routing, order, replay and permission checks. Distinguish acceptance from delivery and a reply. Keep message contents out of logs, persistent caches and notifications. The owner-only Tailscale HTTPS preview provides chat and a minimal read-only overview. Dashboard control, consoles, knowledge and administration stay behind their own authority. Android adds paired root approvals and transcript views through an encrypted channel. [[how/to/pair/the/android/hub.md]] covers trust and rollout limits.

See [[how/does/the/desktop/hub/map/cointos/features.md]] for service coverage and [[what/is/the/desktop/hub/implementation/plan.md]] for build and rollout.
