---
status: green
revised_at: "2026-12-28T12:51:22+00:00"
---

Cointelamateur runs in the shared cointel profile. Use `cointos --profile cointel status`; the retired cointelamateur profile can refuse connections while the current identity is healthy. how/to/migrate/cointel/amateur.md owns deployment placement.

First check `cointos-inference`, `cointos-scheduler@cointel` and `cointos@cointel` user services. An enabled inference service may have been explicitly stopped by a GPU experiment; its watchdog does not restart an explicitly stopped supervisor. [Gufo profiling outage](why/did/gufo/profiling/take/cointos/offline.md) owns that failure mechanism and recovery.

Check the payload-free /dashboard/data projection on loopback port 4222. Compare per-identity input counts, actual phase, telemetry timestamps and token progress over time. Stored instance state:idle can coexist with derived phase:running; canonical GET /instances/ID/status owns that distinction. Fresh native tool completions establish execution, not user-visible acknowledgement.

Trace a late Telegram reply through the controller's `events.sqlite3` by following `events.causation` from `telegram.message` to `message.sent` and then `telegram.message.delivered`. Check the sink delivery and the final receipt's `ok` flag and message ID. Compare the time to send against the time from send to receipt. A handled `telegram_reply_state` record can have a null `reply_event_id` even when delivery succeeded. The dashboard's pending count can include older unrelated events. Check event type and age before retrying.

For a slow send, inspect scheduler `state.sqlite3` metadata for inbox delivery, `context.injected`, step completion, cached and uncached token counts, first-token time and tool order. Compare the acknowledgement rule in the admitted request and continuation prefixes. A tool search before a required acknowledgement can delay replies even when inference is healthy. [[/home/david/.local/state/cointos-health/.knowledge:why/do/new/deliveries/preempt/an/in-flight/qwen4/prefill/at/chunk/boundaries.md]] explains a zero-output step when a follow-up reaches the same conversation.

For dashboard chat, join events.id to deliveries.event for the target. Match mailbox:dashboard-chat inputs to mailbox.dashboard-chat posts by causation. A post proves neither UI display nor task completion.

Match the dashboard instance ID to scheduler records. Completed inference with yielded_for means new deliveries interrupted generation. Match those IDs to messages or lifecycle events. Compare metrics.prompt_tokens, cached_tokens and wall_seconds on completed generations because live cache_tokens includes newly built prefixes. Halogen “not kept” logs show shared cache pressure without identifying the affected owner.

For Gufo `invalid_messages`, inspect the locally filtered canonical request error and the preceding tool's content types. Image input can originate in a tool result even when subsequent user messages are text-only. QFN needs its matching vision projector; Gufo's image capability depends on that deployment. [[how/does/the/scheduler/recover/unsupported/image/input.md]] owns continuation through explicit image rejection. Filter status locally because full configurations contain credentials.

If requests are admitted but token progress is stale, check the inference engine's gated control health, not just HTTP health, info or tokenization. Info intentionally bypasses the serialized gate and can respond while inference is blocked. [Control-health recovery](how/does/inference/control/health/recover/from/stalls.md) owns the gated probe, current operation/phase/age diagnostics, bounded container recovery and the unresolved initiating-operation investigation. A synthetic tiny render can diagnose older frontends that lack the health operation. Capture metadata before resetting the engine.

Check the affected native OpenCode server separately for responsiveness. A saturated listener and failed health/export requests can require recovery of that worker/server on the same session. Do not reset all identities or replace Personal's worker to repair another identity. Replacing only a controller may preserve the underlying engine or native-server fault. Engine replacement preserves canonical conversations but can require minutes of cold prefill.

Verify that interrupted/running inputs settle and new Telegram sink deliveries are accepted before reporting transport recovery. Distinguish transport acceptance from user-confirmed receipt and a partial acknowledgement from completion of the original work.

Process private native evidence locally and expose only timestamps, message/tool types, completion states and content-free error/progress metadata. Do not send retained transcript text, arguments, results or credentials to hosted helpers. A prior long turn resolving on its own does not explain a later outage, and a user's filesystem-search hypothesis needs actual evidence.
