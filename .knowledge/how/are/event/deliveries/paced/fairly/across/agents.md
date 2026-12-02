---
status: green
revised_at: "2026-12-02T13:40:34+00:00"
---

`cointos/service.py` interleaves ordinary deliveries by logical recipient and applies both recipient and subscription burst caps. Defaults are eight attempts per recipient and six per subscription in a ten-second window, configurable through `delivery_burst_limit`, `delivery_subscription_burst_limit`, and `delivery_burst_window_seconds`.

For named identities the recipient budget is identity-wide. For synthetic owners `__interactive__` and `__standalone__`, `_delivery_pacing_target` includes the subscription's execution. Independent managed jobs therefore have independent budgets and fair-order queues, while multiple subscriptions addressing the same execution still share its cap. A synthetic subscription without an execution retains the owner-level fallback. Retries for a held child cannot consume an unrelated execution's budget.

Critical system/lifecycle/respawn deliveries bypass the ordinary flood budget. Budget-deferred deliveries record a monotonic retry deadline at window reopening. The background loop uses the earliest budget or failure-backoff deadline instead of sleeping for its otherwise 60-second push-mode fallback; each tick recomputes budget deferrals. Deferred deliveries remain pending for that retry; explicit holds retain their existing policy and monitoring is unchanged.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m unittest tests.cointos.test_flood_and_context_guard
```
