---
status: green
revised_at: "2026-12-28T03:16:58+00:00"
---

In `cointos/dashboard.py`, `stateOf` resolves each snapshot for the header, Working now, agent roster and details. `workingNow` includes rows with a running, queued, waiting or retrying group. The header counts jobs separately from interactive sessions. It reports missing runtime observations when there is no stronger activity evidence.

Paused, interrupted, exhausted and terminal executions stay out of the work list even if older activity survives. A scheduler event wait takes precedence over a busy Code Mode call. Called tools take precedence over inference telemetry; a retry schedule is distinct from current inference. Local inference uses executing, reading and decoding counts. Scheduler input counts and cumulative tokens cannot establish prefill or decode. Input queued and Inference queued describe different queues.

Each row identifies the agent, job and parent, or interactive session. It shows a job title or known turn trigger, model and available console or viewer control. Doing now distinguishes tool preparation from execution. For example, `execute` shows “Running tool code” because inner MCP calls are private. The native tracker (how/does/the/scheduler/know/what/each/agent/is/doing/right/now.md) supplies thinking, writing and model wait observations. A turn without finer evidence shows “Working”. Rows omit elapsed times. When controls are enabled, each row has a fixed speech-bubble link to /dashboard/chat?to=… beside the Console or View slot. Chat selects the matching agent from its initial roster, using the stable origin for a replacement job. Local decode and prefill rates appear for matching stages.

`tests/cointos/test_dashboard_activity_consistency.py` exercises the page JavaScript with native events and mixed runtime observations.
