---
status: green
revised_at: "2026-12-30T12:32:50+00:00"
---

In android/app/src/main/java/org/cointos/hub/Conversation.kt, Bubble measures the clock separately from the message. When the final line leaves an 8 dp gap and the clock fits vertically, the two LastBaseline values determine the clock offset. Otherwise the clock goes below the text. Document links precede the clock on bubbles with documents.

BubbleContent sizes the bubble from its padded column. A matchParentSize overlay draws the acceptance check at the bottom end inside the trailing inset, so a receipt cannot change wrapping or move the clock even when timestamps are disabled. The check confirms CointOS acceptance, not delivery.

BubbleTimestampTest uses native Robolectric text layout and compares screen coordinates. Set HUB_BUBBLE_FRAME to an absolute PNG path to capture the fixture.
