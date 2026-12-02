---
status: green
revised_at: "2026-12-02T13:46:09+00:00"
---

Native compaction defaults on in worker.settings; only local inference accepts compaction:false. Configuration changes are desired state: the worker reopens the retained session at a quiet boundary to apply them. The pinned native API does not support changing compaction through PATCH /api/config, so active tools are allowed to finish before refresh.

Selected event context and native summaries have separate responsibilities. The default runtime model projects context-v1 at the exact admitted prompt. A private runtime/compaction alias supplies runtime_purpose:compaction, stripped before upstream transport. Summary generation receives inherited startup/event context as data while retaining the native summary task. For preserved ephemeral history, recovery can remove the exact admitted event even without a compaction receipt. Projection then keeps native summary, completed tool trace and current recovery input, injecting only frozen instructions; it does not replay archived history or the old wake. This fallback is nonrecursive even with ambiguous anchors. Cold selection without an explicit retained offset still rejects missing/ambiguous boundaries. Tests in `tests/scheduler/test_context.py` cover these failure paths. Live controller deployment and affected-worker recovery remain to be qualified.

An accepted summary records the compaction boundary; subsequent calls preserve native summary/current tool messages and inject the startup instructions without demanding the removed original prompt.

tests/test_compaction_context.py verifies projection and completed tool-tail preservation. tests/test_native_compaction.py drives a real pinned native runner through generated size rejection, valid summary and successful answer, asserting persona/event context and native summary survive and private purpose metadata stays controller-side. This is mechanism evidence, not model-quality or GPU-throughput qualification.

A size error is passed through as context_length_exceeded so native recovery can run. Only terminal native exhaustion emits context.exhausted and retires execution. Network/quota/ordinary compaction failures must not be mistaken for context exhaustion. Even with automatic compaction, a summary can fail or insufficient history may be replaceable. CointOS owns optional replacement through its exhaustion subscription.
