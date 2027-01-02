---
status: green
revised_at: "2027-01-02T14:50:57+00:00"
---

CointOS Hub is a unified Kotlin Compose Multiplatform client in `android/` (`shared/`, `app/`, `desktop/`) serving both Android and Linux Desktop. The app opens on Home with live throughput charts, hardware gauges and a searchable agent directory. A row opens the preferred agent page, while its speech bubble opens Chat directly. The directory shows delegated work and context refresh through [[how/does/android/hub/show/delegated/work/and/context/refresh.md]].

Each agent has four pages in physical left-to-right order:

- **Chat** occupies the left edge so a rightward reply swipe cannot page away. Chat omits the page tab strip. The server filters out exchanges between agents under the [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] contract. On Android, Enter inserts a newline and Send submits; on Desktop, Enter submits and Shift+Enter inserts a newline. Both platforms support quoted replies, file attachments and voice dictation (Android `AudioRecord`, Desktop `javax.sound.sampled` 16 kHz mono PCM16). See [[how/does/the/android/hub/composer/work.md]].
- **Transcript** presents session messages and their parts in strict chronological order. Tool summaries expand in place, so inspecting an outcome preserves its position. Scrolling back pauses following until the reader returns to the live end. See [[how/do/live/transcript/pages/work.md]].
- **Overview** shows live scheduler state (Prefilling, Decoding, Benched, Idle) and the model in the page body alongside context usage, agent details and delegated jobs. Hosted and local model labels use one format without locality suffixes. A separate player row sends Resume, Pause or Stop. Configure contains a full-width red Delete button for every agent. One confirmation explains that deletion includes dependent jobs. See [[how/does/android/hub/overview/control/and/wipe/agents.md]].
- **Calendar** groups upcoming runs by device date using the schedule’s public description rather than private instructions.

The top panel has the same height across Chat, Transcript, Overview and Calendar. Its only text is the agent’s display name and status. Never add a model or backend field to this panel, even conditionally. Home directory rows likewise omit model and provider information.

Both targets render cached message content before refreshing the selected thread. Background alerts deliver message text and alarms on Android via `MessageJob.kt` (see [[how/does/the/android/hub/background/message/notification/work.md]]) and on Linux Desktop via `notify-send` (`DesktopNotifications.kt`), routed by the active interaction station ([[how/do/notifications/route/by/the/user/s/active/interaction/station.md]]). Browser chat and the local web dashboard remain available alongside Telegram. See [[how/does/the/desktop/hub/map/cointos/features.md]] and [[what/is/the/desktop/hub/implementation/plan.md]].
