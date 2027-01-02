---
status: green
revised_at: "2027-01-02T12:59:38+00:00"
---

The Android Hub APK's version ledger: each published versionCode/versionName and what shipped to phones. Update this leaf at publish time (see `how/to/publish/the/android/hub/apk.md`). OTA compares versionCode only, so an unchanged code never reaches phones; since commit 70727c0e the publisher refuses a code that does not exceed the published manifest unless `--force` is given. Codes 50-52 were skipped when gradle jumped from 49 to 53 to align versionName with the code.

| Code | versionName | Shipped |
|---|---|---|
| 65 | 0.62 | Overview shows model and live state with Resume/Pause/Stop. Local running dots pulse only during observed GPU slices. Configure confirms Delete once. |
| 64 | 0.61 | Removed `· Draft` status badge and `Drafts` menu filter from the Home directory. |
| 63 | 0.60 | Emergency phone alarm (`raise_alarm`): full-screen lockscreen alert + looping alarm-stream siren and vibration persisting until dismissed (includes build 62 header fix). |
| 62 | 0.59 | The agent header keeps the same height on every page because it shows only the agent name and status. |
| 61 | 0.58 | Android transcripts use a flat terminal-style timeline with live tool previews. |
| 60 | 0.57 | Home directory rows omit the model and provider while non-Chat agent headers retain them. |
| 59 | 0.56 | Transcript events use compact rows with a vertical guide. Thinking text uses a warm grey tone. |
| 58 | 0.55 | Removes the unused agent-page preview switch without changing notifications. Dictated messages carry a mic. Directory rows and non-Chat headers identify the model. Configure edits the agent’s orientation through paired settings. |
| 57 | 0.54 | Dictation retries a lost chunk without rewinding. Missing streams replay unpublished audio without previews while new audio can arrive during recognition. Chunk timings correlate by stream and offset. |
| 56 | 0.53 | Overview shares Configure’s pause/resume action. Transcript shows nested event fields and numbered batches, including message.sent bodies. A spinner replaces running status text while static marks show outcomes. |
| 55 | 0.52 | Animated scrolling for live transcript updates, earlier turns, returning to latest and chat pinning. User drags take priority while growing assistant text keeps its paced reveal. |
| 54 | 0.51 | Live/History banner panel and Raw/Log toggle removed completely from the transcript (80a76041). The first publish of that removal kept code 53 and looked dead on-device, so this bump is what delivered it; phones below 53 also receive the red-mic dictation set here. |
| 53 | 0.50 | Red-mic dictation: red lock mic with tap-to-stop, only the red mic during held and locked dictation (no timer or gesture hints), slide-up hands-free and slide-left discard, streamed voice previews with pause-bounded queueing until acknowledged. Same build batch: coloured terminal-style transcript with Markdown and expandable calls, inter-agent messages excluded from the chat tab, model names on Overview and headers, Manage renamed to Configure. |

![[what/is/the/android/hub/version/ledger/before/build/53.md]]
