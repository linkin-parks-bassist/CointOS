---
status: green
revised_at: "2026-12-28T16:48:17+00:00"
---

Settings → Message notifications requests POST_NOTIFICATIONS on Android 13+. With opt-in and permission on direct_messages, MessageJob alternates network one-shots #1204 and #1205 so scheduling a successor cannot replace the running job. Each completed check, including a failed read, requests a check 60–120 seconds later. If the deadline overrides connectivity, skip offline reads. Android can defer jobs beyond that window during Doze or under quota. Persisted network job #1203 checks every 15 minutes and restores a missing chain. Resume, boot and package replacement reconcile both schedules. Opting out cancels all three IDs and clears alerts. Force-stop requires relaunch.

The paired GET route `inbox?after=<seq>&since=<ms>` returns an immediate snapshot because paired SSE requires a single target. MessageJob calls checkInbox with the opt-in timestamp when the cursor is zero. Each page includes up to 100 ascending message.sent events from user.messages or mailbox.dashboard-chat addressed to user or mailbox:dashboard-chat with stable agent origins. Follow full advancing pages up to five requests per batch. On later I/O failure, deliver completed pages. After fetching, recheck origin, permission and opt-in generation. On Main, filter against the latest committed cursor and displayed sequences, group alerts privately by sender and advance the cursor without suspension. An immutable PendingIntent opens the originating Chat.

InboxTest covers overlapping replies and paging. MessageJobTest uses Robolectric to check alternating jobs, recovery, failed reads, dismissible DM alerts, seen suppression and opt-out. See [[how/does/android/hub/cache/conversations.md]] for offline rendering.
