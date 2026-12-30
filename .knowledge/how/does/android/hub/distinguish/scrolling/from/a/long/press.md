---
status: green
revised_at: "2026-12-30T12:34:35+00:00"
---

A stationary hold opens actions on an agent, message, document or inline media tile. Once a vertical drag starts, pausing with a finger down cannot open a menu. Only a new press re-arms the gesture.

`ListMenuGesture` observes each directory or timeline list. Compose nested pre-scroll marks user drags even at a boundary, while `LazyListState.isScrollInProgress` guards the moment a hold fires. The observer returns zero consumption so scrolling keeps control. The timeline shares this guard across bubbles, including their document links, and inline media. Keep the recognizers independent of menu visibility so opening actions does not restart touch handling. Full-screen media owns a separate viewer outside the list.

`MessageMenuTest` exercises pauses, subsequent presses and list-motion cancellation under Robolectric.
