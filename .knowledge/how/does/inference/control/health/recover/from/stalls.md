---
status: green
revised_at: "2026-11-30T08:24:54+11:00"
---

The Halogen frontend's info endpoint bypasses its serialized control gate. Successful info, tokenization or HTTP health does not establish that rendering or native inference can proceed. The content-free control operation health acquires the same gate as render/prefill/think, returns ok:true, and changes no owners or model state. Info exposes the current control operation, phase and age without prompts, token arrays or tool content.

agent_runtime.engine supervises readiness and control liveness separately. It first ensures the configured container and reads info; loading/readiness failures keep the existing retry behavior. After readiness, it probes control health with control_health_timeout seconds (default 30). A failed control probe stops only that inference container with a five-second graceful bound, then the next supervision iteration recreates it. An explicit supervisor shutdown does not initiate recovery. Agent workers and canonical conversations are independent of the container; engine cache replacement can require substantial cold prefill.

A live incident showed both Amateur and Professional queued without token progress while info and tokenization responded immediately and a tiny synthetic render timed out. Controller replacement alone did not clear it; inference-container replacement restored render and concurrent prefill. Professional also needed recovery of an unresponsive native OpenCode server. The initiating native operation was not captured, so its underlying failure and the user's filesystem-search hypothesis remain unproven. Future operation metadata narrows that investigation; the watchdog fixes the supervision blind spot rather than proving the original native defect resolved.

Generated test_engine_health.py holds a fake prefill while info remains responsive, verifies the health probe waits for the gate, checks operation metadata and unchanged owners, and verifies that control failure triggers bounded container recovery while startup failure or explicit shutdown does not. Owner-cache and prompt-guard tests remain applicable.
