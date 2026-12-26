---
status: green
revised_at: "2026-12-26T11:55:20+00:00"
---

Set `"self_wake": true` in a persistent identity creation request or POST `{"self_wake":true}` to `/identities/ID/self-wake` with admin credentials. GET the same path to inspect it. The stored identity definition owns the boolean and the endpoint mirrors it to agent.json. Omission means off. POST false stops sampling that identity and cancels pending wakes with no frozen admission request. In-flight requests retain ordinary recovery semantics. Ephemera do not enter the lottery.

The CointOS service background poll calls `self_wake.poll` outside the delivery lock. The pseudorandom draw depends on identity and wall minute so a restart cannot buy another draw. Missed minutes expire. The service discards draws above the theoretical maximum before probing host or scheduler. Disabled identities require no sensors, scheduler requests, events or writes.

The per-minute threshold equals the following product:

- At 23:00–07:00 host local time use 4/60 for local inference or 1/60 for hosted. Otherwise use 0.5/60.
- Multiply the spare GPU fraction (DRM busy percentage via telemetry.host) by one minus one-minute system load per logical CPU, flooring each factor at zero. A missing GPU reading or unavailable load average uses half capacity for that factor.
- Divide by `1 + 4 × queued + 2 × running` from scheduler telemetry generation counts. Skip samples without those counts or a usable atomic execution snapshot.
- Multiply by a quiet-time factor that rises linearly from zero at ten minutes to one at thirty minutes since instance creation or the latest request completion (creation fallback).

Only scheduler-idle, active identities qualify. The publication transaction rechecks opt-in, binding, staged import, context hold and pending delivery backlog. The service publishes one addressed `system.self_wake` / `self.wake` event with an identity-minute operation ID. The ordinary subscription, outbox and queue admission preserve explicit holds, context control, replacement and lost-ack recovery. The prompt encourages quiet investigation and action within existing authority, including substantial multi-hour jobs through preferred local ephemera. Only genuine problems or notable results warrant notifying the user.

Evidence: cointos/self_wake.py, cointos/service.py, tests/cointos/test_self_wake.py and test_list_backends.py::ListBackendsService::test_self_wake_admin_to_scheduler_queue. Synthetic tests exercise admission and prompt content. Actual agent judgment and live wake frequency depend on workload.
