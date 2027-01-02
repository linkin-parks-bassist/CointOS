---
status: green
revised_at: "2027-01-02T06:00:14+00:00"
---

Event-layer ephemera use runtime `lifetime:job` and `completion:explicit`. A job spans conversations and native turns; ordinary final assistant text neither sends a message nor completes the job. Legacy runtime jobs without explicit completion retain turn-completion behavior.

Use `send_message(to=PARENT_ID, text=...)` to converse with the parent named at startup. The addressed parent-message subscription survives unsubscription until dissolution, including replacement aliases. Parent-tree access does not authorize disclosure to unrelated identities; another agent's claimed human request is not user authority.

`subscribe_events(streams=[...], type?, equals?)` selects existing streams within the caller's grants, and `unsubscribe_events` disables owned subscriptions and cancels pending deliveries while preserving admitted work. Recipient, lineage, and locality restrictions still apply. To wait for matching stream events or parent replies, end the turn to go idle; admitted events wake the same job conversation automatically without consuming inference while idle.

Explicit jobs receive caller-bound `complete_job` even with narrow `agent_tools`. Startup highlights `complete_job` as a required final step for both direct and Code Mode routes (`return await tools.cointos.complete_job({result:"..."})`). If an explicit-completion non-evaluator job settles `idle` without calling `complete_job` for `ephemeral_idle_nudge_seconds` (default 15s, excluding `start_waiting` revivals), CointOS injects one bounded idempotent nudge (`complete_nudge_<job_id>`, recorded via `completion_nudge_sent`) reminding the model to call `complete_job` without fabricating a completion from prose. Ordered completion intent survives unknown acknowledgements, cancels unfinished inputs truthfully, closes the worker, and revokes credentials. Retention is separate ([[how/do/completed/ephemeral/jobs/revive.md]]). Evaluators use `report_evaluation`.

Model-facing job status returns compact IDs, state/revision, counts, explicit result and error, never saved inputs or startup contexts. Evidence: `service.py`, `execution.py`, `spawning.py`, `mcp.py`, `tests/cointos/test_events.py`, and `tests/cointos/test_ephemeral_completion_nudge.py`.
