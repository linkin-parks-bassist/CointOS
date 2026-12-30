---
status: green
revised_at: "2026-12-30T13:21:31+00:00"
---

In android/app/src/main/java/org/cointos/hub, AgentPage.selectTab snaps SectionMotion to the tapped page before selecting it. This keeps Transcript and its HTTP request out of the Overview → Chat path. Drag gestures still render adjacent pages and settle on release.

ControlSheet keys the editor by Hub session and agent ID. Each server session keeps the last successful settings per agent in memory. Repeat visits show these controls while a background request refreshes them. The sheet labels a refresh failure and retains cached controls. Confirming a change invalidates the entry before submission, so the next load must fetch fresh settings. Scheduler settings do not use this cache.

Controls.kt uses bounded lazy lists for delegation choices and schedules. SettingsPage.kt uses one for the agent picker. Delegation search matches provider IDs or display labels. HubLatencyTest measures tab taps, repeat visits and expansion of 96 delegation choices under Robolectric; the host times are not device frame measurements.
