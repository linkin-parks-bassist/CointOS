---
status: green
revised_at: "2026-12-11T21:38:02+00:00"
---

The standalone scheduler treats snapshots as opaque complete inference state. `control_socket.py` uses the same `save`/`restore` contract for conventional KV caches and hybrid/recurrent engines; it never branches on model names or assumes truncating KV restores recurrent state. The engine owns layout, compatibility, storage and physical restoration. Manifests bind an exact token prefix to engine identity and a namespaced handle.

Restoration considers matching snapshots longer than the held prefix, longest first. Engines advertising `snapshot_restore_owner: true` can restore into the caller's owner, including from a different compatible owner. After restoration the scheduler selects with desired tokens and checks the returned prefix against the manifest. This initializes adapter history after eviction without trusting a token count alone. Older backends keep their legacy restore route. A failed restore that clears a resident also clears the scheduler's stale held cursor; ordinary prefill rebuilds from the actual position.

Resident rewind checkpoints and complete snapshots have different lifetimes. Qwen4's cheap checkpoints retain recurrent/GDN, PLE, draft-preceding and next-logit state while depending on that owner's existing attention prefix. The owner keeps its prompt guard and initial anchor in an eight-point ring across lane switches and long decode. `prompt_guard` and `keep_prefix` use the scheduler's existing 32-token assistant-opening split. Graceful resident persistence includes the ring and its protected boundaries.

The Qwen4 bridge's complete snapshots include attention, recurrent/PLE, draft and continuation state, so they can restore after owner eviction. Non-VMM snapshots use engine-owned files; VMM snapshots use shared immutable pages and copied registers and remain trunk-only. Both return opaque handles with accounted storage bytes. The bridge bounds its process-local LRU by 64 handles and 8 GiB by default; `QWEN4_SNAPSHOT_MAX_BYTES` changes the budget and `QWEN4_SNAPSHOT_DIRECTORY` changes the storage base. Complete captures require `snapshots: true`; resident guards do not. Process-local snapshots are separate from graceful restart persistence and do not promise crash recovery.

Evidence: `tests/scheduler/test_snapshot_portability.py` checks both representations, stronger-prefix restoration, cross-owner reuse, stale identities, divergent tokens and failed-restore cursor cleanup. Qwen4 `serve/tests/test_control_backend.py` exercises real transport/adapter dispatch and post-eviction generation from restored logits; `native/checkpoint_policy_test.cpp` checks ring ownership and persistence. These CPU checks do not establish device replay exactness or general throughput.
