---
status: green
revised_at: "2026-12-24T22:05:42+00:00"
---

Run `scripts/verify-live --prefill-cadence 90 --json` during ordinary local work. This mode opens only the dashboard stream and emits aggregate statistics. It counts a positive reading when the newest prefill timestamp advances, including the receipt on exit. It measures monotonic arrival gaps from phase entry through exit for complete phases lasting at least 0.5 seconds. Exit 0 requires at least five readings per active second and no gap above 200 ms. Exit 1 indicates a miss. Exit 2 indicates missing evidence or a stream error.

With unchanged batching, a 90-second observation of normal Halogen work delivered nine fresh readings in 2.151 active seconds across two complete phases (4.18 Hz, maximum gap 332.74 ms). Six shorter phases were excluded. This misses sustained 5 Hz on the current path. The sample does not establish a throughput cost for alternate batch sizes. Compare matched prefill token counts and durations separately before tuning. [[how/is/live/local/decode/throughput/measured.md]] explains native sampling and delivery.

Proof:

```bash
.venv/bin/python -m pytest -q -p no:warnings tests/cointos/test_live_probes.py::PrefillCadenceTests
```

Tests cover the cadence calculation and offline detection. Live measurements depend on the workload.
