---
status: green
revised_at: "2026-12-30T18:37:57+00:00"
---

Conversation.kt treats the first loaded thread as history. A new head drives one 180 ms entrance for the new rows, so recycling a lazy item cannot replay the entrance. The send button crossfades to pending progress over 120 ms. The server echo supplies the actual outgoing bubble. While reading history, incoming events preserve the visible key. Jump or a new outgoing event animates back to the tail.

Chat pins and transcript scrolling use ListMotion to wait for stable-key layout before calling LazyListState.animateScrollToItem. A newer request replaces the previous animation. The list gives user drags priority, while automatic scrolling does not put the reader into history or cancel TailAppend. Loading earlier turns from a short page animates to the page boundary and suspends following until the reader returns.

MessageMenu.kt lifts actions within Material’s popup transition. MainActivity.kt animates only the destination for 190 ms so the old AgentPage cannot keep following a thread. SectionSwipe.kt owns the separate gesture-driven section transition.

For Robolectric evidence set HUB_MOTION_FRAMES to an existing absolute directory before launching Gradle. ChatMotionTest checks intermediate and settled positions with the Compose clock paused. TranscriptScreenTest checks the previous tail's position across frames as a new turn arrives, as well as progressive text reveal and returning from history. SectionMotionTest covers section gestures and reply dragging.
