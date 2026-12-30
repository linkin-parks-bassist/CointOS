---
status: green
revised_at: "2026-12-30T14:24:16+00:00"
---

In `Design.kt`, `StatusDot` uses a Compose infinite transition with a 1,200 ms sine ease that reverses between 100% and 55%. Running pulses the green dot’s opacity, whereas `refreshing_context` scales the radius of a solid `Site.Handoff` blue dot so it keeps its contrast against light and dark surfaces. Only the 10 dp canvas draw callback reads animated state. All other phases remain still, including executing and generating. `RunningDotTest` and `AgentMenuTest.refreshingRowAndHeaderPulseBlueUntilIdle` check native Robolectric frames across a repeat and the switch to idle. Set `HUB_MOTION_FRAMES` to an existing absolute directory to save PNGs.
