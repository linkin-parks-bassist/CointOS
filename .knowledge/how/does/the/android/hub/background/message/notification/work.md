---
status: green
revised_at: "2026-12-28T07:11:11+00:00"
---

Settings → Message notifications opts in, requesting POST_NOTIFICATIONS on Android 13+ with a settings fallback when blocked. A persisted JobScheduler job (MessageJob #1203, network-required, 15-minute best-effort) pulls the paired-only inbox projection GET `/dashboard/chat/paired/inbox?after=<seq>&since=<ms>`. The first request uses the opt-in timestamp when the cursor is zero; otherwise since is 0. Each snapshot returns up to 100 ascending message.sent events from user.messages or mailbox.dashboard-chat addressed to user or mailbox:dashboard-chat, with stable agent origins and a cursor.

A full page with an advancing cursor triggers another request, up to five pages per job. If a later request fails with an I/O error, the job delivers the completed pages so the next poll can resume from their cursor. After fetching, the job filters already-displayed sequences before grouping the batch privately by sender. An immutable PendingIntent opens the originating chat via hub.select(chat=true).

There is no ongoing foreground service, so idle or offline may delay delivery. Force-stop requires relaunch. A forced job run on an API 34 emulator with the app process killed verified tap routing. JVM tests cover backlog paging. Unforced cycle timing, reboot and Doze behaviour are unverified.
