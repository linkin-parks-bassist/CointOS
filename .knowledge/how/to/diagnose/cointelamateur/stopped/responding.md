---
status: green
revised_at: "2026-12-05T10:27:03+00:00"
---

Cointelamateur runs in the shared cointel profile. Use `cointos --profile cointel status`; the retired cointelamateur profile can refuse connections while the current identity is healthy. how/to/migrate/cointel/amateur.md owns deployment placement.

First check `cointos-inference`, `cointos-scheduler@cointel` and `cointos@cointel` user services. An enabled inference service may have been explicitly stopped by a GPU experiment; its watchdog does not restart an explicitly stopped supervisor. [Gufo profiling outage](why/did/gufo/profiling/take/cointos/offline.md) owns that failure mechanism and recovery.

Check the payload-free /dashboard/data projection on loopback port 4222. Compare per-identity input counts, actual phase, telemetry timestamps and token progress over time. Stored instance state:idle can coexist with derived phase:running; canonical GET /instances/ID/status owns that distinction. Fresh native tool completions establish execution, not user-visible acknowledgement.

For a late Telegram acknowledgement while Amateur is working, compare native inbox delivery, tool order and the outbound reply linked to the incoming event. Check the acknowledgement rule in both the admitted request and candidate continuation prefixes. A tool search or attachment inspection before the reply is an ordering failure even when inference is live. Amateur showed each pattern under Qwen3.8-Flash-Next before the 06:13 AEDT Qwen4 switch on 5 December 2026. Later Qwen4 traces also show the failure. These observations establish recurrence across both deployments; their different requests and unmatched replies do not measure relative reliability.

For Gufo `invalid_messages`, inspect the locally filtered canonical request error and the preceding tool's content types. Image input can originate in a tool result even when subsequent user messages are text-only. QFN needs its matching vision projector; Gufo's image capability depends on that deployment. [[how/does/the/scheduler/recover/unsupported/image/input.md]] owns continuation through explicit image rejection. Filter status locally because full configurations contain credentials.

If requests are admitted but token progress is stale, check the inference engine's gated control health, not just HTTP health, info or tokenization. Info intentionally bypasses the serialized gate and can respond while inference is blocked. [Control-health recovery](how/does/inference/control/health/recover/from/stalls.md) owns the gated probe, current operation/phase/age diagnostics, bounded container recovery and the unresolved initiating-operation investigation. A synthetic tiny render can diagnose older frontends that lack the health operation. Capture metadata before resetting the engine.

Check the affected native OpenCode server separately for responsiveness. A saturated listener and failed health/export requests can require recovery of that worker/server on the same session. Do not reset all identities or replace Personal's worker to repair another identity. Replacing only a controller may preserve the underlying engine or native-server fault. Engine replacement preserves canonical conversations but can require minutes of cold prefill.

Verify that interrupted/running inputs settle and new Telegram sink deliveries are accepted before reporting transport recovery. Distinguish transport acceptance from user-confirmed receipt and a partial acknowledgement from completion of the original work.

Process private native evidence locally and expose only timestamps, message/tool types, completion states and content-free error/progress metadata. Do not send retained transcript text, arguments, results or credentials to hosted helpers. A prior long turn resolving on its own does not explain a later outage, and a user's filesystem-search hypothesis needs actual evidence.
