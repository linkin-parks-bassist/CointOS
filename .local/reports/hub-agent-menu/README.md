# Android Hub: agent overview

## Entry points and changes

Inventory from `android/app/src/main/java/org/cointos/hub/`. The table compares the original routes with the new ones. Shortcuts from other screens share one `ControlSheet`; no second controller or preference store was introduced.

| Owner | Before | After and reason |
|---|---|---|
| `MainActivity.Screen`, `Directory` | Home → persistent agent row opens Overview unless Chat is preferred. Speech bubble forces Chat. Wide screens keep the list beside the page. Search/close/clear, More → Drafts/All agents, Sync, Server, and connection retry/diagnosis belong to Home. | Unchanged so list filters and server actions stay outside individual agents. |
| `Directory.AgentRow`, `Conversation.AgentDetails` | Long press → Manage agent or Agent details (selectable name, current/requested state, warnings, ancestor links). | Retained for direct access without entering a thread. |
| `MainActivity`, `MessageMenu`, `SettingsPage` | Matching notification link and Forward recipient selection open Chat. Settings → Manage an agent → Load agents if empty or choose a name. Settings also owns global previews, notifications, updates, Server/test/save and scheduling/service health. Dashboard → Adjust scheduling. Root access review/Next/Approve/Deny overlays any page. | Unchanged because these are alternate entrances or system-wide actions. |
| `AgentPage`, `SectionSwipe`, `Hub` | Chat → Transcript → Overview → Calendar by header or body swipe; tabs except in Chat, where tapping the header opens Overview. Back: Transcript → Chat, Calendar → Overview, otherwise supervisor or list. | Same order because Chat's left edge protects right-swipe reply. Tabs now provide the only explicit Chat and Calendar links on Overview. |
| `AgentPage.OverviewPage` | Role, purpose, last active, requested state, model locality, warnings and summary retry; Ephemera list; Chat and Calendar cards; Manage agent unless archived; supervisor. | Identity and notices → Recent activity (draft/message or privacy state, scheduled count) → Manage agent → Related agents (supervisor, active direct children with status and traffic). This keeps a long child list from burying controls. Archived pages retain their previous overflow management access via the card. |
| `AgentPage` overflow | Manage agent, Sync now, hide/show message times, open chat/overview first. | Overview uses the card instead of a duplicate menu item. Other pages retain Manage agent. Sync now refreshes thread, roster and transcript; **On this phone** separates both per-agent display preferences from host actions. |
| `Conversation`, `MessageMenu`, `Media`, `Calendar` | Chat: jump to latest, swipe reply/cancel, Copy/Reply/Forward/Details, view files, media Play/Controls/Retry and Save to device, compose, attach/remove, voice hold/send/cancel, send/retry. Transcript: Load earlier turns or Live. Calendar: dated upcoming runs, Try again on failure. | Unchanged because these actions belong to the content they affect. |

## Manage agent (`Controls.AgentEditor`)

| Before | Now | Why |
|---|---|---|
| Pause/Resume beside Stop; Delegate after schedules | Work → Pause/Resume, Delegate a task (task text, automatic or searchable model, Start) | Keep common actions clear of Stop. |
| Manage schedules and Automatic check-ins separated by delegation and model | Schedule → pause/resume each schedule, automatic check-ins with daily maximum and Save | Both determine when work starts. |
| Model plus Advanced → Expert · local scheduling | Model and resources → search/switch model, Local scheduling (priority and reserved slot) | Keep resource choices together without a nested expert menu. |
| Insights mixed with settings | Usage and access → conversation capacity, event sources/delivery including disabled types, workspace boundaries, workspace and permissions | Group readouts so the editable sections remain distinct. |
| Advanced → Pause with ephemeral agents; Stop at top | Pause or stop work → Pause with supervised agents, Stop agent | Put broad effects last. |

The sheet keeps retry, confirmation/cancel, request feedback and refresh. Persistent-only controls still depend on the server response; unavailable schedules, optional metrics and Stop for an already stopped agent stay conditional. Further editors can join the relevant group without changing the swipe sequence.

## Verification

`AgentMenuTest` uses Robolectric with a fixture roster to exercise single routes, the per-agent opening preference, Calendar navigation and child selection. It checks vertical order in the real editor and verifies the schedule ID, children flag and stop request after taps. No live changes are submitted.

The first clean run without motion capture passed both new tests but `SectionMotionTest.sectionDrag` could not find the moving composer at line 69. The retained gate uses the same `HUB_MOTION_FRAMES` capture mode as Hub 43, which draws test views during motion. This does not establish timing reliability without capture.

JDK 21, from android/ with HUB_MOTION_FRAMES exported to the worktree's frames directory: `./gradlew --offline clean testDebugUnitTest assembleDebug`. All 158 tests passed across 39 suites with zero skips. Every XML in xml/ matched Gradle's originals by filename and bytes. See build.log and build.exit (0). Tested Android Git tree: `dcbfdbd7cfedbe2f86233bf69e9b443354554956`.
