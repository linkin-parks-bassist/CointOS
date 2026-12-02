---
status: green
revised_at: "2026-12-02T01:12:36+00:00"
---

Add per-subscription event acknowledgement, retention, and replay: retain delivered events in each subscription's durable queue until the receiving agent confirms processing via a minimal one-line MCP tool call (e.g. `ack_event`), replaying unacknowledged deliveries on crash, restart, or context-exhaustion replacement. Track acknowledgements per subscription rather than per stream.

Add event-flood / DDoS protection: rate-limit, coalesce/batch, or pace bursty streams (especially `delivery_mode: "inject"`) with backpressure and load balancing so event deluges cannot blow an agent's context window or starve lifecycle processing.

Add sustained `push_loop` lag/backlog detection to `cointos-health-sidecar` (liberalized cooldowns and 2-agent concurrency are live).

Bring the remaining quick tests under the 100 ms budget. `scripts/test` reports them (24 at last count: the heavier events, spawn-contract and hosted-recovery scenarios, at 0.1–0.26 s serially). Replace their test-chosen sleeps with event waits or rewrite them as narrower synthetic tests.

Remove CointOS polling in favour of event-driven waits (David's standing preference): the scheduler's 1 s `maintain` pass, `suspended_tool`'s 0.5 s disconnect poll, the dispatch-pool idle `poll_seconds` sleep and the active-turn input-admission polling below. Use pidfd, SQLite commit notification, waiter events and `call_later` deadlines.

Make kt cheaper in `~/Projects/knowledgetrees` (it costs about 0.3–0.4 s CPU per call against real trees, mostly repeated root resolution). Memoise within a command and let `kt-mcp` call an already-loaded kt instead of spawning one per tool call.

Design granular priority configuration beyond the `identities`/`interactive`/`ephemera` weights (how/are/scheduling/priorities/configured.md).

Obtain hosted backends' context and output sizes from the provider instead of the 131072/32768 discovery guess, once David picks the source (why/must/cointos/and/opencode/report/the/same/token/and/context/numbers.md). Then unify the default output limit used by `local_client.py`, `control_socket.py` and `discovery.py`, and check whether OpenCode `small_model` requests can become the instance's latest usage read by rollover.

Complete privileged installation and live verification of the root-owned health guardian; installation is blocked because the remote operator cannot complete desktop sudo authentication. Reconcile the health sidecar's separately access-controlled private knowledge tree to remove the invalid clean-stop/benchmark outage exemption. Add authenticated bounded maintenance policy only if explicitly requested; clean systemd stops do not authorize suppressed monitoring.

Verify the remaining clean-break rename paths on the next live session: confirm Codex spawns `cointos.codex_mcp` and a fresh ephemeral runs under `cointos_scheduler.worker`.

Replace active-turn input-admission polling with database notifications, multiplexing database commit, native completion and process-exit readiness. Incoming events should trigger context injection at the next safe native boundary.

Add bounded liveness recovery for a live-but-unresponsive native OpenCode server while preserving sessions and user holds, and add automatic idle reaping (stop, preserving transcripts and state) for `completion:explicit` ephemera that finish turns without calling completion so they do not accumulate RAM and `inotify` instances.

Investigate any recurrence of the independent engine outage using `control_operation` phase/age and container logs captured before replacement. Distinguish normal bounded operation time from an indefinite stall.

Qualify representative long-context performance, sustained hosted-provider reliability and semantic triggers. Desktop verification remains deferred under the no-computer-use instruction.

Preserve Cointelpersonal's live worker and native session throughout follow-up work. Keep Work data confined to the user's authorized provider and return only sanitized technical evidence to the OpenAI parent.
