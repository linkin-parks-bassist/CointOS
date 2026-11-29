---
status: green
revised_at: "2026-11-30T03:12:33+11:00"
---

Cointelamateur runs in the shared `cointel` profile. Use `cointos --profile cointel status`; the retired `cointelamateur` profile can refuse connections while the current identity is healthy. `how/to/migrate/cointel/amateur.md` owns deployment placement.

Check the payload-free `/dashboard/data` projection on loopback port 4222, selecting the cointelamateur identity and its execution telemetry. Compare running/completed input counts and native activity over time. The instance's stored `state: idle` alone can coexist with derived `phase: running`; use canonical `GET /instances/ID/status` as described in `what/owns/execution/lifecycle/state.md`.

Fresh decode observations and completed native tool calls establish ongoing execution, while several injected inputs can remain running until the turn finishes. They do not establish user-visible acknowledgement. Check that inputs complete and a new `sink:cointelamateur.telegram` delivery is accepted before reporting transport recovery. Retain the distinction between accepted transport delivery and a user confirming receipt.

When private native inspection is necessary, process retained content locally and expose only timestamps, message types, tool names and completion states. The deployment owner documents sensitive retained history. Do not send transcript text, tool arguments, results or credentials to hosted helpers.

Live metadata on 30 November 2026 showed seven running inputs clear together after ongoing tool activity, followed by an accepted Telegram delivery without intervention. This supports observing progress before restarting; it does not establish the cause of every future silence.
