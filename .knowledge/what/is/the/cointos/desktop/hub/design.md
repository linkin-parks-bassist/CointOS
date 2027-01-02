---
status: green
revised_at: "2027-01-02T13:19:44+00:00"
---

Android Hub is the primary native client. The Kotlin/Compose app opens on Home with live throughput and a searchable directory. A row opens the preferred agent page, while its speech bubble opens Chat directly. The directory shows delegated work and context refresh through [[how/does/android/hub/show/delegated/work/and/context/refresh.md]].

Each agent has four pages in physical left-to-right order:

- **Chat** occupies the left edge so a rightward reply swipe cannot page away. Chat omits the page tab strip. The server filters out exchanges between agents for all three clients under the [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] contract. Enter inserts a newline. Send submits the draft. See [[how/does/the/android/hub/composer/work.md]] for quotes, attachments and dictation.
- **Transcript** presents session messages and their parts in strict chronological order. Tool summaries expand in place, so inspecting an outcome preserves its position. Scrolling back pauses following until the reader returns to the live end. See [[how/do/live/transcript/pages/work.md]].
- **Overview** shows live scheduler state and the model in the page body alongside context usage, agent details and delegated jobs. Hosted and local model labels use one format without locality suffixes. A separate player row sends Resume, Pause or Stop. Configure contains a full-width red Delete button for every agent. One confirmation explains that deletion includes dependent jobs. See [[how/does/android/hub/overview/control/and/wipe/agents.md]].
- **Calendar** groups upcoming runs by device date using the schedule’s public description rather than private instructions.

The Android top panel has the same height across Chat, Transcript, Overview and Calendar. Its only text is the agent’s display name and status. Never add a model or backend field to this panel, even conditionally. Home directory rows likewise omit model and provider information.

Android renders cached message content before refreshing the selected thread. Opt-in background alerts include message text and open the sender’s Chat. See [[how/does/android/hub/cache/conversations.md]] and [[how/does/the/android/hub/background/message/notification/work.md]].

The standalone GTK4 client opens on a Home view with live GPU, RAM and decode tiles and the persistent coin agents as searchable cards and sidebar rows, hiding temporary and archived jobs. Selecting an agent opens Chat, Transcript, Overview and Calendar tabs above a shared text composer; Overview renders context, model, state, active children, Resume/Pause/Stop and confirmed Delete. Browser chat and the local web dashboard remain available alongside Telegram. See [[how/does/the/desktop/hub/map/cointos/features.md]] for client boundaries and [[what/is/the/desktop/hub/implementation/plan.md]] for installation and updates.
