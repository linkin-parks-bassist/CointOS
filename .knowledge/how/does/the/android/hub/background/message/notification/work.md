---
status: green
revised_at: "2026-12-28T16:04:02+00:00"
---

Settings → Message notifications requests POST_NOTIFICATIONS on Android 13+. Opt-in schedules MessageJob #1203 as the only periodic inbox check. JobScheduler persists this network-required job with a 15-minute interval, so Android can delay alerts. Resume, boot and package replacement reconcile the saved choice. Opting out cancels the job and clears alerts. Force-stop requires relaunch.

The paired GET route `inbox?after=<seq>&since=<ms>` returns an immediate snapshot because paired SSE requires a single target. MessageJob calls checkInbox with the opt-in timestamp when the cursor is zero. Each page includes up to 100 ascending message.sent events from user.messages or mailbox.dashboard-chat addressed to user or mailbox:dashboard-chat with stable agent origins. Follow full advancing pages up to five requests per batch. On later I/O failure, deliver completed pages. After fetching, recheck origin, permission and opt-in generation. On Main, filter against the latest committed cursor and displayed sequences, group alerts privately by sender and advance the cursor without suspension. An immutable PendingIntent opens the originating Chat.

InboxTest covers overlapping replies and paging. MessageJobTest uses Robolectric to check scheduling, silent empty polls, dismissible DM alerts and opt-out. See [[how/does/android/hub/cache/conversations.md]] for offline rendering.
