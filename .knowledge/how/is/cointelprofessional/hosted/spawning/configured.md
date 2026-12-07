---
status: green
revised_at: "2026-12-07T07:34:02+00:00"
---

Cointelprofessional runs its own inference locally on `local_cointelprofessional` and may spawn ephemera on local or GitHub Copilot backends. David explicitly authorized restoring Copilot spawning. Its retained identity, definition, personal `agent.json` and station permit `allowed_providers: [local, github-copilot]`; the station selects GitHub Copilot as its hosted provider. Keep the explicit provider list when reconciling configuration.

The identity allowance can narrow after delivery of restricted events because it also represents information retained by the agent. An allowance restoration requires explicit user authority. Backend discovery through the identity's authenticated `list_backends` is the first operational check; a child admission and completion qualify actual provider execution. Do not replay failed scheduled jobs automatically.


Verification: the live identity's authenticated `list_backends(provider="github-copilot", budget=true)` exposes 25 Copilot backend choices, and all pass the spawn provider policy using its current parent and station records. The allowance persists after subsequent controller activity. This verifies restored discovery and permission; no provider-execution probe or failed-job replay was performed.
