---
status: green
revised_at: "2027-01-02T05:57:47+00:00"
---

Scheduler input text does not require a context-v1 packet. For a direct native provider (`mode: opencode`), `worker.prepare_native_context` writes `native-context.json` only when an explicit packet is supplied. An omitted or null packet retains the existing prepared identity unchanged; a first plain input does not manufacture an empty identity packet. Explicit packets still use `context.validate`.

This preserves startup and instructions across generic follow-up inputs without making the native worker assume a CointOS context packet exists. The public scheduler remains independent of CointOS context policy. A missing optional packet must not crash the worker or cause replacement-server churn.

Evidence: `cointos_scheduler/worker.py`, `tests/scheduler/test_prepare_native_context.py` and the generated native two-turn fixture in `tests/scheduler/test_native_direct_context.py`.

Proof:

```bash
cd /home/david/Projects/CointOS && COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest tests/scheduler/test_prepare_native_context.py -q
```
