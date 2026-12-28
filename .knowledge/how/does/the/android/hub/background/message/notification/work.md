---
status: green
revised_at: "2026-12-28T04:20:44+00:00"
---

Settings → Message notifications opts in, requesting POST_NOTIFICATIONS on Android 13+ with a settings fallback when blocked. A persisted JobScheduler job (MessageJob #1203, network-required, 15-minute best-effort) pulls the paired-only inbox projection GET `/dashboard/chat/paired/inbox?after=<seq>&since=<ms>` (since defaults to 0 on the initial check): one snapshot returns up to 100 ascending message.sent events from user.messages or mailbox.dashboard-chat addressed to user or mailbox:dashboard-chat, with stable agent origins and a cursor - no per-agent fan-out. Already-displayed sequences are suppressed, notifications group privately by sender, and an immutable PendingIntent opens the originating chat via hub.select(chat=true). There is no ongoing foreground service; idle or offline may delay delivery and force-stop requires relaunch. Proven on API 34 emulator by forced job run with the app process killed (tap landed on the right chat); unforced cycle timing, reboot and Doze behaviour are unverified.
