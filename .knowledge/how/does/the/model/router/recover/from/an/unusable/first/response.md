---
status: green
revised_at: "2026-12-05T05:29:08+00:00"
---

Fresh CointOS spawns offer only permitted local first-response alternatives. The first hosted attempt comes from the parent's explicit backend or hosted selector. If it fails before useful output or a tool attempt, the worker can switch to a local alternative. Existing scheduler instances retain their recorded alternatives, and direct scheduler clients can supply their own permitted list. The worker removes the failed provider from the remaining choices. When the native observer records `access_refused`, `model_unavailable`, or `invalid_request` with an error on the active input, fallback uses that error for `backend.fallback` and backend health. This preserves the native cause when the execution wait returns a generic error. `test_first_response_fallback.py` checks the event and backend health against a native authentication refusal followed by a generic wait failure.

OpenAI authentication refusal first gets at most two central-credential rereads per input. Only a newer copy triggers retained-session recovery before fallback. how/does/the/opencode/oauth/refresh/authority/work.md owns this mechanism. Copilot is restricted to the real ~/Work subtree by router filtering and scheduler admission, including explicit backends and retained fallback lists. The AoE stop requirement remains binding. A final request.failed event with retrying:false triggers a direct Telegram alert from the sidecar, independently of diagnostic models.

This uses the normal worker relaunch and retained native recovery. The job ID, native session, accepted input and message ID stay unchanged. There is no extra credential service, native patch, credential plugin, probe request or replacement-session ledger.

Fallback applies only to a fresh job with its single original input and no imported history, useful text, reasoning or tool attempt. A queued follow-up prevents fallback. Pause, stop, delete and completion remain authoritative. Router choices respect station, directory and parent provider restrictions and compaction settings. Runtime admission fences concurrent provider changes, and CointOS reads the actual backend before disclosing subsequent events.

The independent sidecar uses the same router over cached native backend metadata, trying hosted choices before local inference. Its existing bounded diagnostic child tries another provider after an empty or error-only bootstrap, including a native CLI error with exit status zero. Any usable output or tool attempt ends automatic replay. Both diagnostic and escalation model settings are preferences.

Evidence: scheduler worker/service and CointOS spawning/execution/health_sidecar; tests/scheduler/test_first_response_fallback.py covers holds, finite choices, provider rejection and refusal to replay useful output. test_native_first_response_fallback.py verifies the original job/input/native session completing on a second provider through a real stock OpenCode process. Sidecar tests reproduce the original one-line sign-in error and protect tool attempts.
