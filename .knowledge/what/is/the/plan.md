---
status: green
revised_at: "2026-12-11T22:35:39+00:00"
---

Qualify and deploy idle checkouts: exact checkpoint replay, durable restore after engine replacement, idle capture and live continuation. Preserve logical expiry, private-cache policy, workers and holds. Coordinate Neon's stopped-engine fixture. [[what/is/required/for/idle/snapshots/and/interruption/recovery.md]] owns acceptance.

Attribute any recurrence of the 7 December timeout/pressure through bounded writer/checkpoint timing and endpoint latency, preserving sessions and inference.

Qualify [queue-age telemetry](how/does/scheduler/telemetry/preserve/queue/age/without/inventing/token/progress.md) at the next authorized scheduler replacement, preserving live sessions and holds. Do not restart services for diagnostics.

Qualify child completion with coherent briefs at the next authorized job episode; see [[why/did/the/luna/children/end/turns/without/completing/their/jobs.md]] for the observed misses and evidence limits.

During the next requested official OpenCode update, qualify oversized provider events, native OAuth startup and concurrent renewal; follow [[global:how/to/update/opencode/through/official/releases.md]].

Qualify interactive-session model defaults independently of autonomous child spawning.

Identify what still writes to the legacy `~/.local/share/opencode`, `~/.local/state/opencode` and `~/.cache/opencode`, repoint the `~/.config/opencode/skills` path in the `opencode2` config, then remove the legacy directories.

Verify automatic Codex thread binding after MCP reconnection, preserving active sessions and protected workers.

Integrate `cointos_router` resource visibility into CointOS backend discovery and `list_backends` so a resident large local model such as QFN suppresses competing local backends (for example `Lemonade/*` via `opencode_discovery`) instead of advertising them.

Accept `backend="auto"` in `schedule_event` spawns; omitted backend uses the local default, but the validator rejects `auto` as unknown.

Bring the remaining quick tests under the 100 ms budget. `scripts/test` reports the remaining timing-budget offenders, including hosted recovery, health and event delivery scenarios. Replace their test-chosen sleeps with event waits or rewrite them as narrower synthetic tests.

Finish remaining event-driven conversions (`suspended_tool` disconnects, browser dashboard push). Deliver incoming events at safe native boundaries.

Make kt cheaper in `~/Projects/knowledgetrees` (it costs about 0.3–0.4 s CPU per call against real trees, mostly repeated root resolution). Memoise within a command and let `kt-mcp` call an already-loaded kt instead of spawning one per tool call.

Design granular priority configuration beyond the `identities`/`interactive`/`ephemera` weights (how/are/scheduling/priorities/configured.md).

Obtain hosted backends' context and output sizes from the provider instead of the 131072/32768 discovery guess, once David picks the source (why/must/cointos/and/opencode/report/the/same/token/and/context/numbers.md). Then unify the default output limit used by `local_client.py`, `control_socket.py` and `discovery.py`, and check whether OpenCode `small_model` requests can become the instance's latest usage read by rollover.

Complete privileged installation and live verification of the root-owned health guardian when desktop sudo authorization is available. Exercise the system-manager maintenance window with that installed guardian.

Verify the remaining clean-break rename paths on the next live session: confirm Codex spawns `cointos.codex_mcp` and a fresh ephemeral runs under `cointos_scheduler.worker`.

Add automatic idle reaping (stop, preserving transcripts and state) for `completion:explicit` ephemera that finish turns without calling completion so they do not accumulate RAM and `inotify` instances.

Investigate any recurrence of the independent engine outage using `control_operation` phase/age and container logs captured before replacement. Distinguish normal bounded operation time from an indefinite stall.

Optimize single-token expert projections against the [qualified scalar baseline](does/sharing/attention/keys/across/query/heads/speed/up/qwen4/decode/on/strix/halo.md). Keep [batched attention](does/sharing/cache/tiles/speed/up/the/qwen4/batched/verifier/on/strix/halo.md) and Q8 experimental. VMM, hosted reliability, semantic triggers and desktop work remain deferred.

Preserve Cointelpersonal's live worker and native session throughout follow-up work. Keep Work data confined to the user's authorized provider and return only sanitized technical evidence to the OpenAI parent.

Confirm on the next approved benchmark restore that no `service.unresponsive` or `pipeline.push_lag` alert is emitted during the warm-up ramp, now that commit `5277110d` discards clocks accumulated inside the maintenance window.

Qualify the declared restart window at the next planned deployment: `cointos restart` and `scripts/install --restart` must record a guardian window with no `inference.failure`; raw `systemctl` restarts still need the operator window ([[how/to/install/cointos.md]]).
