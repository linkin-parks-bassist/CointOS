---
status: green
revised_at: "2026-12-03T02:13:55+00:00"
---

Fresh spawned agents use the existing router's ordered, permitted fallback choices. A concrete backend is the preferred first attempt. If the actual first response fails without useful output or a tool attempt, the worker tries the next permitted provider. OpenAI failure therefore falls through to DeepSeek Go where ordinary routing and privacy policy allow it, then other permitted hosted choices and finally local inference. Each failed provider is removed from the remaining choices; exhaustion stops the job with the real error.

GitHub Copilot is work-only under global:how/to/use/github/copilot/with/opencode.md. Current routing has violated that boundary: Akhe and Jesgus used github-copilot/claude-sonnet-5.5 for AoE. Both are stopped under what/is/the/stop/requirement/for/the/aoe/agent/branch.md. Existing station/directory allowlists do not yet enforce the reverse restriction that Copilot is unavailable outside work. First-response fallback does not repair the OpenAI sign-in defect; how/does/the/opencode/oauth/refresh/authority/work.md owns that investigation.

This uses the normal worker relaunch and retained native recovery. The job ID, native session, accepted input and message ID stay unchanged. There is no extra credential service, native patch, credential plugin, probe request or replacement-session ledger.

Fallback applies only to a fresh job with its single original input and no imported history, useful text, reasoning or tool attempt. A queued follow-up prevents fallback. Pause, stop, delete and completion remain authoritative. Router choices respect station, directory and parent provider restrictions and compaction settings. Runtime admission fences concurrent provider changes, and CointOS reads the actual backend before disclosing subsequent events.

The independent sidecar uses the same router over cached native backend metadata, trying hosted choices before local inference. Its existing bounded diagnostic child tries another provider after an empty or error-only bootstrap, including a native CLI error with exit status zero. Any usable output or tool attempt ends automatic replay. Both diagnostic and escalation model settings are preferences.

Evidence: scheduler worker/service and CointOS spawning/execution/health_sidecar; tests/scheduler/test_first_response_fallback.py covers holds, finite choices, provider rejection and refusal to replay useful output. test_native_first_response_fallback.py verifies the original job/input/native session completing on a second provider through a real stock OpenCode process. Sidecar tests reproduce the original one-line sign-in error and protect tool attempts.
