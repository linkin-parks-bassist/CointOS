---
status: green
revised_at: "2026-12-05T12:21:46+00:00"
---

Working now in `cointos/dashboard.py` (`renderNow`) has one row per persistent agent, job or interactive session that is working. Something counts as working when its phase is running or queued, it has live GPU telemetry, or the scheduler reports a native turn in progress (how/does/the/scheduler/know/what/each/agent/is/doing/right/now.md).

- **Who:** the name, and whether it is an agent, a job with its parent, or an interactive session.
- **Working on:** a job's title, or a persistent agent's turn trigger: a message from someone, a finished job, a timer or a Telegram message. Under it, how long the turn has run.
- **Doing now:** what it is doing, in words: the tool it is running, thinking, writing, waiting for the model, waiting for the GPU, reading its context, generating or retrying. Tool labels use OpenCode's built-in names (`shell`, `read`, `edit`, `write`, `grep`, `glob`, `webfetch`, `websearch`, `subagent`, `skill`, `todowrite`). `execute` is OpenCode's Code Mode, a script that calls the agent's MCP tools, so its label is "Running tool code"; the tools it calls are not visible without reading the script. Under the label is the live decode rate while generating locally, otherwise how long the current step has run. There is no trail of earlier tool names: David found it meaningless, since nearly every call is `execute`.
- **Model**, then a Console or View button.

Durations count up each second only while someone is working. With nobody working, the panel says so. It replaced both the jobs list and the per-agent lanes that the Local inference panel used to show.
