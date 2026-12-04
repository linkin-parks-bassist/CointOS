---
status: green
revised_at: "2026-12-04T07:13:01+00:00"
---

David does not accept a dashboard that reflows, resizes or moves things around its contents, or text that wraps or overflows. The page in `cointos/dashboard.py` (`_HTML`) therefore follows these rules:

- Every panel has a fixed height and scrolls inside with `scrollbar-gutter: stable`, so a scrollbar appearing never changes width.
- Tables use `table-layout: fixed` with fixed column widths, sticky headers and fixed 48 px rows; group rows are 30 px.
- Buttons, the connection pill, the header control slot and the search box have fixed sizes. Conditional controls change `visibility`, not `display`. Agent details and scheduler settings open as dialogs, never as expanding rows or inline forms.
- Every text line is a single line (`white-space: nowrap`) cut with an ellipsis (class `t`). Hovering a cut line sets its tooltip to the full text, plus any help text the element carries.
- A section replaces its children only when its rendered markup changes (`swap`), and keeps its scroll position. Relative times (`data-at`, `data-due`) and live rates (`data-rate`) update text in place.
- Ordering is stable: agents by name, jobs and sessions newest first, lanes by name. Rows move only when items appear or finish, not when their activity changes.
- The headline number sits in a fixed-width box, so digit changes never shift its unit.
- The throughput chart's vertical scale starts at 100 tok/s and only grows, to the next round step above a higher observed rate. A scale fitted to the visible window squeezed and stretched the curve as peaks entered and left it.

Verification is a headless browser check against a mock backend, not a unit test. Across changing data and idle and busy phases, no probed panel moved or resized, and no text node wrapped or overflowed without an ellipsis, in either control or read-only mode.
