---
status: green
revised_at: "2026-12-30T19:33:41+00:00"
---

Android Hub is the primary native client. The Kotlin/Compose app opens on Home with live throughput and a searchable directory. A row opens the preferred agent page, while its speech bubble opens Chat directly. The directory shows delegated work and context refresh through [[how/does/android/hub/show/delegated/work/and/context/refresh.md]].

Each agent has four pages in physical left-to-right order:

- **Chat** occupies the left edge so a rightward reply swipe cannot page away. The header omits the model name and tab strip. The server filters out exchanges between agents for all three clients under the [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] contract. Enter inserts a newline. Send submits the draft. See [[how/does/the/android/hub/composer/work.md]] for quotes, attachments and dictation.
- **Transcript** presents session messages and their parts in strict chronological order. Tool summaries expand in place, so inspecting an outcome preserves its position. Scrolling back pauses following until the reader returns to the live end. See [[how/do/live/transcript/pages/work.md]].
- **Overview** shows context usage, agent details, controls and delegated jobs. Configure opens the available agent settings.
- **Calendar** groups upcoming runs by device date using the schedule’s public description rather than private instructions.

The non-Chat headers show model information when available. Home directory rows also display it in 0.56. **Unresolved:** David previously reverted the Home labels and has not authorized removing the reintroduced labels. His decision on that specific change determines whether they stay.

Android renders cached message content before refreshing the selected thread. Opt-in background alerts include message text and open the sender’s Chat. See [[how/does/android/hub/cache/conversations.md]] and [[how/does/the/android/hub/background/message/notification/work.md]].

The standalone GTK4 client pairs a searchable agent tree with a live text thread. Browser chat and the local web dashboard remain available alongside Telegram. See [[how/does/the/desktop/hub/map/cointos/features.md]] for client boundaries and [[what/is/the/desktop/hub/implementation/plan.md]] for installation and updates.
