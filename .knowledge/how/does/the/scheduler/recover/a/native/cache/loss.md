---
status: green
revised_at: "2026-12-18T22:06:17+00:00"
---

A native control error that means the resident KV/prefix is gone is recoverable cache loss, not a backend failure. `native_http.call` raises `CacheLost` when the reply starts `lost:` or reports `requires resident draft state` / `attach_draft on a fresh sequence`. `control_socket.step` catches it in both the `prefill` and `think` paths, releases the caller's namespaced owner and returns `cache_reset: true`; the loop then selects again and re-prefills, so logical history survives and no manual resume is needed.

A foreign control client or direct `/v1` request can rebind the single-owner engine between the scheduler's separate `select` and `prefill`/`think` calls, returning `requires the bound owner`. `control_socket._call_bound` reselects the same owner after verifying the exact retained prefix and retries the failed operation once; if the retained tokens are gone it raises `CacheLost`, entering the same bounded cache-reset recovery (`tests/scheduler/test_native_binding_recovery.py`).

Resets are bounded per turn. `state['cache_resets']` counts them and the third failure raises `native control: <error> (persisted after 2 cache resets)`. That keeps a genuinely persistent condition from looping an owner over a large prompt forever: it surfaces as a non-transient `inference.error` (RuntimeError) instead, which the sidecar classifies as a turn failure. The count is per request state, so a later turn starts clean.

This cap does not repair a persistent engine-side loss. On 11 December the served MTP engine failed every decode because each new resident was created without a draft image; the cap reduced an endless prefill loop to three attempts per turn, and only the engine fix (NativeBackend must keep the `--mtp` draft path and pass it to `create_resident`) restored turns. Read a repeated `persisted after 2 cache resets` error as an engine or configuration defect, not as more cache churn.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest -q tests/scheduler/test_native_http.py tests/scheduler/test_native_binding_recovery.py
```
