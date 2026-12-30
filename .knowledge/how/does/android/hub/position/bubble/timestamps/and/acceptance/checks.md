---
status: green
revised_at: "2026-12-30T13:16:26+00:00"
---

In `android/app/src/main/java/org/cointos/hub/Conversation.kt`, `Bubble` places the clock on its own row at the trailing edge of the padded column, below the message and any document links. Incoming and outgoing bubbles use the same rule regardless of wrapping.

`BubbleContent` sizes the bubble from its padded column. A `matchParentSize` overlay draws the acceptance check at the bottom end inside the trailing inset, so a receipt cannot change wrapping or move the clock even when timestamps are disabled. The check confirms CointOS acceptance, not delivery.

`BubbleTimestampTest` checks the rendered bounds with native Robolectric. Set `HUB_MOTION_FRAMES` to an existing absolute directory for `timestamps-single.png` and `timestamps-multi.png`. `HUB_BUBBLE_FRAME` accepts an absolute PNG path for the multiline fixture.
