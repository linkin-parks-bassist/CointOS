---
status: green
revised_at: "2026-12-04T07:34:40+00:00"
---

Live native decode streams frames of 1–16 tokens every 80–160 ms. Fed into a moving average as impulses, they make a sawtooth of a few tok/s. A chart resampled at times that slide with the clock then shimmers, because each redraw lands on different teeth. David saw this as the curve jiggling.

The page in `cointos/dashboard.py` (`ingest`, `spread`, `rateAt`, `drawLive`) avoids both effects:

- Each pushed frame becomes the tokens generated since the previous frame. The page computes them from the scheduler's decayed counts using the scheduler's `tau_seconds`, then spreads them evenly over the interval that produced them, at most 0.25 s.
- Tokens land in fixed 0.25 s buckets of scheduler time, per instance and in total. A moving average with the page's own time constant `TAU`, 1 s, is integrated exactly over the buckets for the headline, each agent's live share and the two-minute chart. David found the scheduler's 3 s constant followed much too slowly. The page's constant is independent, so changing it needs only a CointOS restart.
- The display runs 0.35 s behind the clock, so the buckets it shows are complete.
- Chart points sit at fixed bucket times, so drawn history slides without changing shape.
- After a (re)connection or an `offline` event, the first frame only re-anchors the total to the scheduler's figure, converted to the page's constant. It is not read as a burst of new tokens.
- With no frames the rate falls towards zero on its own. The page animates on every frame only while the rate is above zero or nonzero history remains in the chart window.

Verification is a headless browser check against a mock 55 tok/s GPU that time-slices between two agents with 0.6 s prefill gaps. Drawn history changed by 0.0 px between frames captured 1.2 s apart. While busy, the headline averaged 44.9 tok/s against a true 45.8, not the sum of slice speeds, and dipped visibly during each prefill gap. After decode stopped it fell by e^-0.5 per half second. `tests/cointos/test_live_telemetry.py` pins the spreading, the bucket integration and `TAU`.
