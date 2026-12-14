---
status: green
revised_at: "2026-12-14T05:38:39+00:00"
---

`cointos/service.py` interleaves model-facing deliveries by logical recipient and applies both recipient and subscription burst caps. Defaults are eight attempts per recipient and six per subscription in a ten-second window, configurable through `delivery_burst_limit`, `delivery_subscription_burst_limit`, and `delivery_burst_window_seconds`.

Named identities share an identity-wide recipient budget. For synthetic owners `__interactive__` and `__standalone__`, `_delivery_pacing_target` includes the subscription's execution. Independent jobs therefore have independent budgets and fair-order queues, while subscriptions addressing the same execution share its cap. A synthetic subscription without an execution retains the owner-level fallback.

Only subscriptions with `action: respawn` bypass pacing and run ahead of ordinary deliveries. Model-facing `agent.lifecycle*`, `system.tools` and `system_default` observations use ordinary caps. Exempting lifecycle streams allowed an 86-observation backlog to monopolize the delivery lock and delay runtime push ingestion; notification importance does not make that backlog replacement control work.

An explicit job, identity or scheduled-job hold raises `DeliveryHeld`. `_deliver_batch` refunds its reserved slots because admission was prevented. Held rows retain pending status, exact hold error and bounded failure backoff. Generic errors consume budget. Runtime state is checked on retry, preserving resume and successor handling.

The Telegram `!i` exception in [[how/does/proactive/context/rollover/work.md]] retains ordinary pacing and explicit holds. A context-guard hold returns `CONTEXT_GUARD_HELD`, refunds slots and records held backoff capped at 60 seconds. Stale errors are replaced once per held target/subscription. One guard classification is reused per recipient per batch; low-usage classification expires after `context_guard_cache_seconds` (default five). A durable hold in `context_control.py` overrides this cache until replacement and continuation admission. That controller also owns the single save/refresh notice. Respawn success clears only the replaced target's backoff.

Budget deferral leaves the full delivery pending and records a monotonic retry deadline at window reopening. Background waits use the earliest budget/backoff deadline rather than the 60-second push fallback; each tick recomputes deferrals. Repeated ticks do not reopen an active pacing window. No notification is dropped by pacing.

`test_lifecycle_delivery_pacing.py` reproduces an 86-row lifecycle backlog, verifies six observations per window with replacement first, preserves the pending tail, and drains it without duplicate admissions. It fails against the historical stream-prefix exemption. These generated tests do not establish bounded individual HTTP latency or live deployment.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m unittest tests.cointos.test_flood_and_context_guard tests.cointos.test_lifecycle_delivery_pacing
```
