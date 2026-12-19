---
status: green
revised_at: "2026-12-19T06:57:32+00:00"
---

Keep local step tuning in a sibling file named <config stem>.profiles.json. The cointel installation uses ~/.config/cointos-scheduler/cointel.profiles.json. See examples/cointel.profiles.json. Profiles tune a selected backend and do not load models or change routes. Before restarting, preview declared routes with:

```bash
.venv/bin/cointos-scheduler profiles --config ~/.config/cointos-scheduler/cointel.json
```

Each named profile has an exact match on model, adapter and namespace and a settings object. Alias routes share the same match. Use a distinct namespace when changing incompatible engines. Duplicate selectors and invalid controls fail validation. Unmatched routes retain their own defaults. Hosted and request routes are untouched. A sibling file supersedes inline backend_profiles.

For Qwen4 native, resident_guards uses advertised checkpoint capabilities and prefix selection to skip eager saves. prefill_progress_tokens sets the suffix size within a scheduling quantum. resident_injection uses retained exact-prefix selection on intentional context yields. save_terminal_ephemera=false releases completed and deleted one-shot owners without writing a retirement snapshot. defer_idle_saves queues idle snapshots behind active pool work. The optional positive `idle_snapshot_interval_seconds` limits routine idle saves per instance binding. The Qwen4 profile uses 3600 seconds. Omission preserves immediate eligibility. This leaves the route’s `snapshots` switch and interruption and retirement policies intact. Halogen uses its native cache behavior.

chunk_tokens, read_chunk_tokens and initial_prefill_chunk_tokens apply per matching route. Common settings including slice_seconds supply dashboard defaults when all local step routes agree. Persisted dashboard overrides apply after preview and are keyed by the active set of local step model, adapter and namespace triples when profiles are enabled. Without profiles the original scheduler settings key applies.

Evidence in cointos_scheduler/backend_profiles.py, service.py, inference_control.py and tests/scheduler/test_backend_profiles.py.
