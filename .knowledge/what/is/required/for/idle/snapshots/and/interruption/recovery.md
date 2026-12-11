---
status: green
revised_at: "2026-12-11T22:35:32+00:00"
---

Idle snapshot and interruption recovery are required for every supported local inference architecture. The scheduler must support opaque complete-state snapshots for conventional KV caches and hybrid/recurrent engines, without branching on model names. Qwen4 restoration must include recurrent/GDN, PLE, draft and attention state; arbitrary KV truncation is not sufficient.

Whenever an agent becomes idle, capture resumable state at an accepted native boundary. Continuation should restore from RAM or disk instead of rebuilding the prefix. Resident rewind checkpoints and complete snapshots have different lifetimes; capabilities and memory costs must be truthful. Idle capture must preserve accepted tool effects and follow the scheduler's sole execution authority, so a new admission, user hold or replacement cannot race an independent cache controller.

Sudden event/context injection and thought cancellation must retain the largest exact committed prefix and continue promptly. Preserve startup/event anchor semantics, valid native working history and safe tool-protocol boundaries. A changed token prefix cannot reuse incompatible model state. Recoverable misses rebuild only the necessary suffix; unsupported claims of warm reuse are forbidden.

The 900-second persistent-context expiry remains unchanged. A cold logical episode selects its current startup/event window while retaining compatible initial-prompt checkouts and snapshots of the next selected context. Cache retention must not resurrect expired conversation.

Local operational snapshots are allowed for retained private sessions even with diagnostics disabled. Model state and token IDs encode prompt information; these files remain protected local cache data. Explicit completed-turn discard disables completed snapshots.

Preserve local-only and explicit private-retention boundaries. Operational snapshots accelerate the authoritative native transcript and scheduler state; they do not become conversation history, completed-effect receipts or permission to disclose contents.

Implementation and qualification are owned by [[how/does/the/scheduler/restore/portable/inference/snapshots.md]].
