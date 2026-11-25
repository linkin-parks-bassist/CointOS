---
status: green
revised_at: "2026-11-26T08:48:04+11:00"
---

CointOS is intentionally stopped and its startup disabled for the Coin2OS replacement. Preserve factory_enabled:false and all paused work without restarting it. The remaining switch semantics apply only to an explicitly authorized legacy reactivation. Set factory_enabled:false in installed ~/.CointOS/config/cointos.json before that reactivation. It is a startup setting, not hot-reloaded. Source defaults to false and installation retains the installed value. Missing fields retain legacy factory behavior.

Personal mode admits work driven by Coin, user/tool requests, timers, reminders and explicit events. Automatic discovery Stewards, gardening, audits, project construction/integration, supervisors and First Responders are disabled, including supervision/recovery around requested Operators. Token/GPU milestones, idle capacity and failures alone create no agents. Existing implicit helper tasks remain suspended. Explicit nonproject role dispatch through API run_role/scout marks dispatch_requested and can run; timer occurrence replays preserve this distinction. System Operators remain available through their normal explicit dispatch route. Project pipeline work still requires factory re-enablement.

Keep current projects disabled in config/projects.json; enablement alone cannot bypass the factory switch. CointOS, pigen and todo-cli remain disabled. The two-hour runtime-review Steward wake is paused in its owning wake registry. Other user reminders and requested schedules remain available. Only explicit intent should resume paused schedules or project backlogs.

During an explicitly authorized legacy personal-mode run, keep requested inference/session functionality online. Current Coin2OS inference and events belong to the independent sibling services. This policy changes agent creation/admission, not tool permissions or user authority. Preserve tasks, queues, sessions, branches, receipts, files and accepted results.

Do not use cointos up/go after replacement deployments; that would restart the retired framework. Re-enabling the factory later requires setting the flag true, restarting the daemon and selecting projects/schedules to resume after inspecting preserved work.

The switch controls admission; stop/hold existing implicit agents at the deployment boundary. The user's clarification specifically authorised disabling an already-running Operator Supervisor; it was stopped and held while its Operator remained running. The deployment preserves active requested sessions and is assisted system maintenance, not autonomous acceptance.

Focused tests cover no automatic supervisors/recovery at milestones/failures, retained helper suspension, requested Operator admission, explicit role/timer replay and upgrade retention. Broader source qualification remains limited by notification conversation, host harness-preflight and legacy/native migration failures; native competence and sustained remote reliability are separate.
