---
status: green
revised_at: "2026-12-06T02:16:07+00:00"
---

Managed OpenAI `chatgpt-token-sharing` workers obtain access-only credentials for the selected canonical OpenCode account. Stock OpenCode owns the rotating refresh grant and its native credential lock. Worker transcripts and sessions remain isolated. Other credential methods follow [[how/does/opencode/model/discovery/work.md]].

Before launching a worker, the parent obtains usable canonical access. A fresh private database is initialized by stock OpenCode with empty configuration, then seeded with access, its real expiry and a refresh placeholder. Existing private rows are replaced the same way. Built-in provider initialization precedes configured plugins, so marking access expired at launch can send the placeholder through the stock refresh implementation and produce a false revoked-login error.

The native context plugin replaces the token-sharing refresh method. Its context hook acknowledges readiness through the private Unix socket after plugin activation has applied the registration. The parent then marks the private row stale so subsequent resolution checks canonical access through that socket. SQLite commit propagation subscribes before reading and preserves usable expiry until readiness; a shared seed lock prevents a pre-readiness update from overwriting the acknowledged state. Retained workers with the older socket protocol accept the new plugin's readiness probe as an optional 404 response. Those parents require worker replacement to adopt the new Python renewal helper.

When canonical access needs renewal, the parent launches a short-lived stock native server against the canonical data and lock locations, with an isolated configuration containing the credential resolver. An explicit `cointos-resolve` native command activates plugins and invokes `integration.connection.resolve` for the pinned account. It makes no model request. The temporary native session is deleted and the helper server is reaped. Running `models` with a resolver in plugin setup does not establish activation on official 2.4.5 and can exit without a renewal receipt.

An active input can record renewal-needed before terminal provider failure. A refused access generation is invalidated only if canonical still contains that exact token; a newer generation is preserved. Changed access permits bounded retained-session recovery under existing holds and account constraints. Actual provider revocation requires account-holder authorization. Subscription allowance is separate.

Evidence: `openai_lease.py`, the native context and credential resolver plugins, `worker.py`, and `tests/scheduler/test_openai_lease.py`. The real-native startup fixture checks usable bootstrap access before the hook and parent resolution afterward, then aborts before inference. Two concurrent native helpers redeem one generated grant using the stock lock; the exchange fixture disables the real ChatGPT plugin to prevent startup network exchanges. Idle commit propagation and refusal recovery are covered separately. These tests qualify the mechanism; live token rotation and sustained hosted requests require operational evidence.
