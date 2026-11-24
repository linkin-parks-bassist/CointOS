---
status: green
revised_at: "2026-11-25T10:53:53+11:00"
---

The new system places identity and event policy above the standalone execution runtime. This upper layer manages persistent identities, polls or connects to event sources, exposes subscribable event streams, and connects identities to those streams. When a subscribed event fires, the layer wakes the corresponding agent with the event information and its identity context. It instructs the lower runtime to create agent instances, feeds them requests, consumes their output and explicitly stops/deletes instances. The lower runtime supplies execution and persistence mechanics rather than deciding those policies.

Each persistent identity has access to its own private knowledge tree and the global knowledge tree. The identity is a durable semantic entity distinct from any backing daemon PID, runtime execution handle, conversation/session identifier or GPU cache. Its event subscriptions and private knowledge should remain associated with that identity as backing processes are replaced. Event envelope format, subscription delivery/order/replay semantics and deletion/retention rules remain design work; no exactly-once external-effect guarantee is established.

A separate class is named ephemera. Ephemera have no persistent identity, perform one job and disappear when that job completes. Identified agents may freely spawn them. Absence of identity does not eliminate the runtime handle needed to address a running job or return its result. Private-tree/global-tree access for ephemera, delegated context/permissions, result retention and cleanup semantics have not yet been specified; do not infer that spawning grants unrestricted access to the parent's private knowledge.

The intended architecture is a bespoke, modular, pluggable, event-driven successor drawing on experience with CointOS. The upper layer defines identities, subscriptions and routing; what/are/the/requirements/for/the/standalone/scheduler.md defines the commanded execution layer. Product names, repositories, APIs and the implementation sequence remain unsettled. These are requirements for the new system, not authority to alter existing live CointOS identities or inhabitants.
