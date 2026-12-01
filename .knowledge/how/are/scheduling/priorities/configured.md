---
status: green
revised_at: "2026-12-02T07:55:42+11:00"
---

The CointOS Scheduler runs one weighted lottery over every eligible contender. Each slice, instance n wins with probability w(n) / Σw, so low-weight work slows down but never starves. There are no priority levels. The instance field `priority` is accepted for compatibility and does not affect selection. Strict levels are a regression: the agent-runtime rewrite (agent-runtime `d671f05`) silently replaced v1's weighted lottery with `min(priority)` levels, and coins then shared slices with their own jobs on equal terms.

David's required ordering is ephemera < user-driven interactive work << coins, expressed as lottery weights. The CointOS config (for example `~/.config/cointos/cointel.json`) sets them in `priorities`, and defaults in `cointos/priorities.py` apply when keys are absent:

```json
"priorities": {"identities": 1000, "interactive": 100, "ephemera": 2}
```

- `identities`: persistent identities (coins). An identity definition's own `weight` overrides this class. On each start, CointOS pushes the resolved weight onto every live identity execution through the scheduler's `POST instances/ID/configuration` (`{"weight": W}`).
- `interactive`: jobs spawned directly from an interactive session (parent `__interactive__`).
- `ephemera`: jobs spawned directly by an identity, and scheduled jobs.
- Deeper descendants inherit their parent job's weight. An explicit `configuration.weight` at spawn wins, so Coin keeps full control.

Local interactive OpenCode bindings and private sessions are scheduler `driver: external` instances. The scheduler config key `external_client_weight` (for example `~/.config/cointos-scheduler/cointel.json`) overrides their weight at request time. Keep it equal to `priorities.interactive`, because the two configs are separate. Jobs admitted before a weight change keep their frozen weight until they finish.

More granular per-role priority configuration is wanted later but not yet designed.

Evidence: `cointos_scheduler/scheduler.py` (`pick`), `cointos_scheduler/service.py` (`scheduling_tier`, `configure`), `cointos/priorities.py`, `cointos/parentage.py` (`spawn_class`), `cointos/spawning.py`, `tests/cointos/test_priorities.py`, `tests/scheduler/test_priority_configuration.py`, `tests/scheduler/test_runtime.py` (`Lottery`).
