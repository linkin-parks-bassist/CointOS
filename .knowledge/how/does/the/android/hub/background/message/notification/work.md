---
status: green
revised_at: "2026-12-28T07:23:33+00:00"
---

Settings → Message notifications requests POST_NOTIFICATIONS on Android 13+. Opt-in starts MessageService, a sticky remoteMessaging foreground service with an ongoing low-importance notification. Resume, boot and package replacement reconcile the saved choice. Opting out stops the service, cancels MessageJob #1203 and clears alerts. Force-stop requires relaunch.

The paired GET route `inbox?after=<seq>&since=<ms>` returns an immediate snapshot; paired SSE requires a single target. MessageService reuses the OkHttp pool, checking after one second during activity. Empty background checks and errors back off independently (1, 2, 4, 8, 16 and 30 seconds). A resumed activity restarts the check immediately. Full batches trigger another check without waiting. A persisted network-required JobScheduler job (#1203, best-effort 15-minute interval) provides a fallback.

Both callers use checkInbox. The initial request uses the opt-in timestamp when the cursor is zero. Each page includes up to 100 ascending message.sent events from user.messages or mailbox.dashboard-chat addressed to user or mailbox:dashboard-chat with stable agent origins. Follow full advancing pages up to five requests per batch. On later I/O failure, deliver completed pages. After fetching, recheck origin, permission and opt-in generation. On Main, filter against the latest committed cursor and displayed sequences, group alerts privately by sender and advance the cursor without suspension. An immutable PendingIntent opens the originating Chat. InboxTest covers overlapping replies, paging and retry cadence. See [[how/does/android/hub/cache/conversations.md]] for offline rendering.
