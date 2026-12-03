---
status: green
revised_at: "2026-12-03T03:31:43+00:00"
checked_at: '2026-12-03T03:34:43+00:00'
---

Retained instance `history` is an initial native-session seed, not controller lifecycle metadata. `store.instance_metadata` removes `$.history` in SQLite before decoding, optionally selecting one instance; `require_instance_metadata` preserves missing-record errors. Controller maintenance/startup, worker liveness checks, quiet backend-policy checks and legacy-station migration use this projection.

Mutation paths reload complete records before writing: failed-worker recovery, backend changes and legacy-station migration preserve retained seeds. Native worker startup and explicit instance/history APIs still read full records. Inference authentication compares IDs first, then loads only the credential-matched complete instance, preserving inference semantics without decoding unrelated histories.

Do not persist the metadata projection as a complete instance. This bound excludes seed payloads, not all instance metadata or all live memory; it does not prove that every original RSS allocation has been identified. A read-only production aggregate found about 35 MB of seed JSON. Ten isolated full-instance reads retained approximately 96 MiB RSS versus approximately 27 MiB with metadata-only reads.

`tests/scheduler/test_instance_read_bounds.py` verifies seed-free quiet checks and unmatched authentication, required-record errors, full seed preservation through legacy-station migration and backend mutation. Request payload bounds have a separate owner: `how/do/scheduler/lifecycle/queries/bound/retained/request/reads.md`.

Proof:

```bash
.venv/bin/python -m pytest -q tests/scheduler/test_instance_read_bounds.py
```
