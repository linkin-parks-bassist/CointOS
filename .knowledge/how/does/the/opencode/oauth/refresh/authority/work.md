---
status: green
revised_at: "2026-12-05T05:32:24+00:00"
---

Spawned ephemera run the same stock OpenCode binary and built-in OAuth implementation as ordinary sessions. CointOS changes authentication storage: the ordinary launcher uses ~/.local/share/opencode2, while worker.environment redirects XDG_DATA_HOME to each instance’s private data directory. OpenCode stores credentials and sessions in that data home’s opencode/opencode.db. Session-store isolation therefore also creates independent authentication stores.

CointOS compensates by copying the selected credential at native setup and reconciling worker updates in the worker's own finally and before the scheduler force-stops it. The copies then run native refresh independently. A rotation in one database does not update the other databases, so the ordinary working connection and a spawned worker can hold different generations of the same credential. This divergence is introduced by the CointOS launch/storage arrangement; no separate authentication requirement for ephemera has been established. Evidence: ~/.local/bin/opencode lines 3–6; cointos_scheduler/worker.py environment, _setup_native_session and _reconcile_credentials. how/does/opencode/model/discovery/work.md owns the copy/reconcile implementation.

David authorized a minimal recovery: on an OpenAI authentication refusal, retry_native_credentials rereads the selected account from the central database at most twice per input, with 0.5 seconds before the second read. Only a newer credential triggers retained-session recovery after native relaunch. The budget survives relaunch; explicit holds and account boundaries remain binding. No changed key means no repeated inference with the same bad key. Permitted fresh-job fallbacks follow. Final failure sends Telegram through the existing sidecar/messenger, without requiring a model. No new authentication service or peer scan is used. Preserve the working sign-in and AoE holds.

No custom OAuth authority or credential-delegation plugin is enabled. The installed binary is official OpenCode 2.4.3; existing processes retain their loaded executable until replaced. Native divergence is not approved. The older oauth_authority.py, plugins/oauth-authority and refresh-only-hook patch are undeployed prototypes.

Pre-repair evidence for the 3 December refusal shows the failed worker at 13:05:57 held the 12:02 generation, expired at 13:02:47, while the AoE lead held the 12:52 generation, expiring at 13:52:36, and kept completing OpenAI turns. The older refresh was refused as invalid_grant/provider.auth. Canonical adoption and synchronization of 58 stale rows preceded the later equal-row comparison; that comparison did not describe failure-time state. Secret values were not printed.

The deployed reconcile_credential change adopts a strictly newer worker row even when canonical advanced, but it does not unify authentication storage or coordinate live refresh. First-response fallback also does not repair this divergence. GitHub Copilot is work-only under global:how/to/use/github/copilot/with/opencode.md; falling back to it for AoE violated that policy.
