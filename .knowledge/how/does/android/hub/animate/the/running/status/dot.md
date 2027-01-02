---
status: green
revised_at: "2027-01-02T08:57:23+00:00"
---

The Overview body shows the selected agent’s scheduler phase independently of delegated-work counts. While Overview is selected and resumed, `OverviewStatus.kt` reads paired `status?to=` again 300 ms after each response. An unavailable observation shows Unknown. If the next request stalls for 500 ms, the old sample expires. Short engine slices can fall between samples. [[how/does/android/hub/overview/control/and/wipe/agents.md]] owns the signal.

Hosted agents pulse green while running. For local agents, only a running observation with `on_engine=true` enables a green pulse. The shared header uses the same motion signal while Overview is open. Surfaces without an engine sample keep local green dots still. Benched is a scheduler phase, not an alias for Paused.

In `Design.kt`, `StatusDot` uses a Compose infinite transition with a 1,200 ms sine ease that reverses between 100% and 55%. An enabled running animation pulses the green dot’s opacity, whereas `refreshing_context` scales the radius of a solid `Site.Handoff` blue dot so it keeps its contrast against light and dark surfaces. Only the 10 dp canvas draw callback reads animated state. All other phases remain still, including executing and generating. `RunningDotTest` and `AgentMenuTest.refreshingRowAndHeaderPulseBlueUntilIdle` check native Robolectric frames across a repeat and the switch to idle. Set `HUB_MOTION_FRAMES` to an existing absolute directory to save PNGs.
