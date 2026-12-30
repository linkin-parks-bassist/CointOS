---
status: green
revised_at: "2026-12-30T20:55:50+00:00"
---

Verify Android on-device per [[what/is/the/desktop/hub/implementation/plan.md]].

Verify [[how/should/voice/dictation/reach/agents.md]] during ordinary live use across fresh terminals, focus changes, all three direct bindings and a deliberate toggle-off beyond ten minutes. Measure hotkey-to-cue latency, first-syllable capture and cue audibility after speaker suspension. Check real room noise, quiet speech and word continuity across decoder windows against the [[how/to/verify/voice/dictation/and/storage/isolation/without/live/speech.md]] baseline. Confirm overlay spacing, centering and disappearance on the compositor.

Verify David’s requested pre-emption of active [OpenCode sessions](how/do/interactive/opencode/sessions/integrate/with/cointos.md) on finalized transcription sends. Use synthetic events to check interruption during generation and blocking tools, idle startup and repeated corrections across turn boundaries.

When an operator enables [[how/do/persistent/agents/wake/themselves.md]], compare overnight and busy daytime wake counts against measured load and check whether user reports stay limited to noteworthy findings. Keep other identities off by default.

Measure whether [Halogen](how/is/live/local/decode/throughput/measured.md) can sustain 5 Hz without slowing prefill.

Profile Qwen4 native prefill cadence, restore, select and generation under controlled memory pressure. See [[how/to/measure/local/ephemeral/inference/overhead.md]].

Compare whole-drive writes and flushes against the baseline during the next local two-agent conversation. Measure fresh workers externally, separating scheduler, event service and journal traffic. After normal scheduler initialization, check the live health-probe plans for `requests_live`, `metrics_cursor` and `metrics_completed_at`. Account for index maintenance separately from first-build writes. Compare logical reads with physical I/O.

Attribute any recurrence of the 7 December timeout/pressure through bounded writer/checkpoint timing and endpoint latency, preserving sessions and inference.

Qualify child completion with coherent briefs at the next authorized job episode; see [[why/did/the/luna/children/end/turns/without/completing/their/jobs.md]] for the observed misses and evidence limits.

During the next requested official OpenCode update, qualify oversized provider events, native OAuth startup and concurrent renewal; follow [[global:how/to/update/opencode/through/official/releases.md]].

Identify what still writes to the legacy `~/.local/share/opencode`, `~/.local/state/opencode` and `~/.cache/opencode`, repoint the `~/.config/opencode/skills` path in the `opencode2` config, then remove the legacy directories.

Verify automatic Codex thread binding after MCP reconnection (pending: no live rebind observed today; the bind point emits no log, so qualification needs a fresh Codex session).

Obtain hosted backends' context and output sizes from the provider instead of the 131072/32768 discovery guess, once David picks the source (why/must/cointos/and/opencode/report/the/same/token/and/context/numbers.md). Then unify the default output limit used by `local_client.py`, `control_socket.py` and `discovery.py`, and check whether OpenCode `small_model` requests can become the instance's latest usage read by rollover.

Complete privileged installation and live verification of the root-owned health guardian when desktop sudo authorization is available. Exercise the system-manager maintenance window with that installed guardian.

Verify the remaining clean-break rename paths on the next live session: confirm Codex spawns `cointos.codex_mcp` and a fresh ephemeral runs under `cointos_scheduler.worker`.

Investigate any recurrence of the independent engine outage using `control_operation` phase/age and container logs captured before replacement. Distinguish normal bounded operation time from an indefinite stall.

Optimize single-token expert projections against [scalar](does/sharing/attention/keys/across/query/heads/speed/up/qwen4/decode/on/strix/halo.md). Measure [sampled MTP](does/reusing/mtp/state/speed/up/qwen4/decode/on/strix/halo.md) separately. Trace fixed-seed scheduler variation. Keep [batched attention](does/sharing/cache/tiles/speed/up/the/qwen4/batched/verifier/on/strix/halo.md) and Q8 experimental. VMM, hosted reliability, semantic triggers and desktop work remain deferred.

Preserve Cointelpersonal's live worker and native session throughout follow-up work. Keep Work data confined to the user's authorized provider and return only sanitized technical evidence to the OpenAI parent.

When the system guardian is active, verify that `cointos restart` and `scripts/install --restart` each record a maintenance window without `inference.failure`. For direct `systemctl` restarts follow [[how/to/install/cointos.md]].

Verify at the next native batch context refusal that the execution exhausts instead of retrying. Check incomplete responses.
