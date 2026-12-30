---
status: green
revised_at: "2026-12-30T11:48:12+00:00"
---

Native Android is the primary CointOS hub. Build it in Kotlin with Jetpack Compose. David should be able to trace a failed timer to a nested job, ask what happened and return to the schedule without losing his draft. The standalone GTK4 app pairs a searchable conversation sidebar with a live text timeline. Keep persistent agents above temporary jobs, show job ownership and distinguish outgoing bubbles by placement while retaining explicit message routes. Keep Telegram, the browser preview and the local dashboard usable in parallel.

## Phone navigation

The Home tab shows “CointOS” as its sole 30sp bold title above the combined throughput graph and searchable list of persistent agents. Use light, flat neutral surfaces with muted accents. ChatAppearanceTest checks the Android foreground and background pairs for a minimum 4.5:1 contrast ratio. Charts use solid lines with a uniform translucent fill. Long press for management or details. Temporary agents and finished work appear under the supervising agent. A dedicated Calendar on each persistent agent groups upcoming runs by device date, with purpose first and source recurrence below. Use public_purpose or profile hub-labels.json for descriptions. Never project private schedule instructions.

The shared Android avatar uses exact agent IDs: `cointelamateur` gets the pale cat with text, `cointelprofessional` the tabby on black and `cointelpersonal` the platypus. Each circular image uses the requested diameter and announces “Avatar for” followed by the display name. Other persistent agents show their initial, while children use the branch glyph.

Each agent’s pages run left to right: Chat, Transcript, Overview, Calendar. Chat stays at the physical left edge so rightward drags cannot page away from a reply. Header, tabs and body track horizontal drags one page without wrapping. Preserve scrolling and rightward message replies. Require 2:1 intent plus 25% travel or an 8% flick at ≥500 dp/s. Fast reversals cancel. Slides settle in 150–210 ms. Chat hides tabs. Reserve a trailing speech-bubble button beside the flexible name and status column instead of showing activity times. The button opens that agent’s messages directly, even from an already selected tablet pane, without changing the normal row preference. Overview presents role, status, recent traffic, delegation and management. Remember message-time and chat-first preferences per server and agent. Keep drafts in memory by stable address and the composer above the keyboard. Respect system font scale. Settings offers per-server preview privacy, updates and diagnostics, agent management and system health. Advanced → Expert exposes host scheduling limits, while the agent’s advanced menu holds reserved local slots. Foreground-only streaming plus catch-up avoids a background polling service and lock-screen message content. Keep Telegram for urgent notifications. Dashboard combines live rates on one time axis with independent scales, hardware gauges and scheduler controls.

Use Material 3 icons, layout and typography in place of redundant visible instructions. Give header actions tooltips and spoken names. Use a status dot for active agents, chevrons for disclosure and standalone filter chips. Keep exact phases accessible, including observed and desired values. Direct chat bubbles convey direction through placement, while other routes need explicit names. Preserve errors, diagnostic results and delivery uncertainty.

## Trust and delivery

Follow [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] and [[how/does/the/desktop/hub/chat/work.md]]. CointOS owns routing, order, replay and permission checks. Distinguish acceptance from delivery and a reply. Keep message contents out of logs, persistent caches and notifications. The owner-only Tailscale HTTPS preview provides chat and a minimal read-only overview. Dashboard control, consoles, knowledge and administration stay behind their own authority. Android adds owner-authorized operator controls, root approvals and transcript views through an encrypted channel. [[how/to/pair/the/android/hub.md]] covers trust and rollout limits.

See [[how/does/the/desktop/hub/map/cointos/features.md]] for service coverage and [[what/is/the/desktop/hub/implementation/plan.md]] for build and rollout.
