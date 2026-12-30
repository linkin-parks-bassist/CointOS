---
status: green
revised_at: "2026-12-30T19:37:55+00:00"
---

The Android Hub APK's version ledger: each published versionCode/versionName and what shipped to phones. Update this leaf at publish time (see `how/to/publish/the/android/hub/apk.md`). OTA compares versionCode only, so an unchanged code never reaches phones; since commit 70727c0e the publisher refuses a code that does not exceed the published manifest unless `--force` is given. Codes 50-52 were skipped when gradle jumped from 49 to 53 to align versionName with the code.

| Code | versionName | Shipped |
|---|---|---|
| 60 | 0.57 | Home directory rows omit the model and provider while non-Chat agent headers retain them. |
| 59 | 0.56 | Transcript events use compact rows with a vertical guide. Thinking text uses a warm grey tone. |
| 58 | 0.55 | Removes the unused agent-page preview switch without changing notifications. Dictated messages carry a mic. Directory rows and non-Chat headers identify the model. Configure edits the agent’s orientation through paired settings. |
| 57 | 0.54 | Dictation retries a lost chunk without rewinding. Missing streams replay unpublished audio without previews while new audio can arrive during recognition. Chunk timings correlate by stream and offset. |
| 56 | 0.53 | Overview shares Configure’s pause/resume action. Transcript shows nested event fields and numbered batches, including message.sent bodies. A spinner replaces running status text while static marks show outcomes. |
| 55 | 0.52 | Animated scrolling for live transcript updates, earlier turns, returning to latest and chat pinning. User drags take priority while growing assistant text keeps its paced reveal. |
| 54 | 0.51 | Live/History banner panel and Raw/Log toggle removed completely from the transcript (80a76041). The first publish of that removal kept code 53 and looked dead on-device, so this bump is what delivered it; phones below 53 also receive the red-mic dictation set here. |
| 53 | 0.50 | Red-mic dictation: red lock mic with tap-to-stop, only the red mic during held and locked dictation (no timer or gesture hints), slide-up hands-free and slide-left discard, streamed voice previews with pause-bounded queueing until acknowledged. Same build batch: coloured terminal-style transcript with Markdown and expandable calls, inter-agent messages excluded from the chat tab, model names on Overview and headers, Manage renamed to Configure. |
| 49 | 0.46 | Each ephemeral agent's backend or local model shown in the Hub header (0946c6fa). |
| 48 | 0.45 | Republish of 47; no APK source change since 47. |
| 47 | 0.44 | Typography and composer pass: 14sp body and composer, 12sp timestamps on a dedicated trailing row, tighter message padding, Material indicator hidden in the composer; tapped tabs open directly with refreshed cached agent controls and visible choices; delegated jobs and context handoffs shown in status; breathing running dot; paced transcript growth. |
| 46 | 0.43 | Native transcript event rendering with a shared jump-to-latest button, website-token theming, time-zone hint removed above calendar dates, clarified empty transcript and reconnect fade. |

Earlier builds, from the bump commits: 45/0.42 pinned scroll fix (latch list drags before Hub menus); 44/0.41 and 43/0.40 messenger animations; 42/0.39 inline image previews and message menus; 41/0.38 bubble timestamps; 40/0.37 calm connection notices; 39/0.36 message actions; 38/0.35 inline media; 37/0.34 voice hold release-to-send; 36/0.33 sender avatars; 35/0.32 the live transcript OTA; 34/0.31, 33/0.30 and 32/0.29 unlabelled build bumps; 26/0.23 notification silence and reply swipe; 25/0.22 hold-to-record voice and the live TUI transcript; 24/0.21 chat swipe and feed fixes; 23/0.20 the foreground connection fix.
