---
status: green
revised_at: "2026-12-05T12:42:22+00:00"
---

`cointos/service.py` interleaves ordinary deliveries by logical recipient and applies both recipient and subscription burst caps. Defaults are eight attempts per recipient and six per subscription in a ten-second window, configurable through `delivery_burst_limit`, `delivery_subscription_burst_limit`, and `delivery_burst_window_seconds`.

For named identities the recipient budget is identity-wide. For synthetic owners `__interactive__` and `__standalone__`, `_delivery_pacing_target` includes the subscription's execution. Independent managed jobs therefore have independent budgets and fair-order queues, while multiple subscriptions addressing the same execution still share its cap. A synthetic subscription without an execution retains the owner-level fallback.

An explicit job, identity or scheduled-job hold raises `DeliveryHeld`, a `ValueError` subclass. `_deliver_batch` refunds that attempt's reserved recipient/subscription slots because admission was prevented. Held rows retain their pending status, exact hold error and failure backoff; their retries cannot starve initial attempts later in the same subscription. Generic errors still consume budget. Runtime state is checked normally on retry, so no cached hold bypasses resume or successor handling.

A context-guard hold keeps the full payload pending and returns `CONTEXT_GUARD_HELD` from `deliver()` instead of raising. `_deliver_batch` refunds the pacing slots and records the same bounded held backoff (cap 60 s), so later push wakes skip the row; it replaces stale errors with one write per held target/subscription. One guard classification — projection config, identity snapshot, telemetry and backend limit — is reused per recipient per batch, so a 200-row held backlog costs one round trip rather than one per row. A low-usage classification expires after `context_guard_cache_seconds` (default 5). A committed context hold in `context_control.py` always overrides this cache and remains closed until replacement and continuation admission. The same controller owns the single save/refresh notice; delivery never maintains a separate warning flag. Respawn success clears only the replaced target's backoff, never the whole map.

Critical system/lifecycle/respawn deliveries bypass the ordinary flood budget and have no reservation to refund. Budget-deferred deliveries record a monotonic retry deadline at window reopening. The background loop uses the earliest budget or failure-backoff deadline instead of sleeping for its otherwise 60-second push-mode fallback; each tick recomputes budget deferrals. Explicit holds and monitoring retain their existing policy.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m unittest tests.cointos.test_flood_and_context_guard
```
