---
status: green
revised_at: "2026-12-30T13:15:49+00:00"
---

`StatusDot` in `Design.kt` animates only `running` (case-insensitive). Although `executing` and `generating` share the green ink, they stay still. A Compose infinite transition reverses a 1,200 ms sine ease between full and 55% opacity. Only the 10 dp canvas draw callback reads animated state, so ticks do not recompose the row. Leaving running drops the transition and restores full opacity. `RunningDotTest` samples native Robolectric frames across a repeat and the switch to idle; set `HUB_MOTION_FRAMES` to an existing output directory to save the PNGs.
