---
status: green
revised_at: "2026-12-26T12:12:03+00:00"
---

Set `"self_wake": true, "self_wake_per_day": 16` on persistent identity creation or POST `{"self_wake":true,"self_wake_per_day":16}` to `/identities/ID/self-wake` as admin. GET returns both settings and `self_wake_used_24h`. The identity definition owns configuration and the endpoint mirrors changes to agent.json. Defaults are off and 8. POST requires the boolean and preserves the configured budget when omitted. Budgets are integers from 0 to 1440. False or zero cancels pending wakes without a frozen admission request. In-flight requests retain ordinary recovery semantics. Ephemera do not participate.

The rolling 24-hour cap counts system publications by identity-minute operation prefix in the existing event ledger. Payload scrubbing, disabling, replacement and restarts preserve usage. Each publication counts once even if delivery retries or is later cancelled. An event exactly 86400 seconds old leaves the window. The publication transaction rechecks usage, configuration, minute, identity binding, staged import, context hold and delivery backlog. Only active scheduler-idle identities qualify. The addressed `system.self_wake` / `self.wake` event uses ordinary subscription, outbox and queue admission, preserving holds and lost-ack recovery.

The service calls self_wake.poll outside the delivery lock. Each identity and wall minute determine one repeatable draw. Missed minutes expire. Disabled agents need no sensors or scheduler requests. Draws above the theoretical ceiling skip both.

For positive budgets the target interval I is 1440 minutes divided by the budget. Progress p is minutes since the last wake divided by I, capped at 1.2, or 0.75 without recent history. The base chance per minute is min(1, weight × 2^(8 × (p − 0.5)) / I). Weight is 1 by day and overnight 3 for local or 2 for hosted. Multiply by spare GPU and CPU fractions (DRM busy percentage and one-minute load per logical CPU, floored at zero spare, half spare if missing). Divide by 1 + 4 × queued + 2 × running generations. Missing generation counts or execution snapshot skip the sample. Quiet time since creation or latest turn ramps the multiplier from zero at ten minutes to one at thirty. Actual usage depends on available idle time.

The prompt asks agents to investigate quietly within their remit and report only genuine problems or noteworthy results. Check host local time before dispatch. Prefer local ephemera overnight (23:00–07:00) to use idle GPU capacity and hosted backends during the day. Run multi-hour local jobs only overnight.

Evidence: cointos/self_wake.py, cointos/service.py, tests/cointos/test_self_wake.py and test_list_backends.py::ListBackendsService::test_self_wake_admin_to_scheduler_queue.
