---
status: green
revised_at: "2026-12-02T12:27:54+00:00"
---

`cointos_scheduler/oauth_authority.py` implements an opt-in, undeployed refresh authority for OpenCode's `openai` / `chatgpt-token-sharing` method. Credential mirroring and shutdown CAS reconciliation do not enable it or prevent concurrent native refreshes.

The authority stores explicitly enrolled token families in a private SQLite database. Known refresh-token lineage selects an account and enrollment epoch. Older worker caches resolve to that account's current generation; unknown families are rejected. Explicit re-login requires enrollment CAS and rotates the epoch so old workers cannot enter the replacement account. A per-authority process lock serializes redemptions. Before its single network attempt, the authority durably commits an attempt marker. Publication checks account, epoch, generation and attempt with SQLite CAS. Uncertain transport outcomes or process crashes leave the marker and block automatic redemption until fresh enrollment; retrying a possibly consumed refresh token is unsafe.

`plugins/oauth-authority` delegates refresh through a bounded secret-over-stdin subprocess. It requires the native refresh-only hook patch, preserving native login, revoke and labels. It is not installed in live configs. Every consumer of an enrolled family, including normal OpenCode and retained workers, must delegate before deployment is safe. Isolated native databases remain required; shared XDG and whole-database copying are forbidden substitutes.

OpenCode v2.4.1's supported `integration.method.update` cannot override only refresh while preserving authorization. `tests/scheduler/test_oauth_native_hook.py` proves with an isolated native runtime and synthetic OAuth that partial updates are ignored while full implementations replace authorization. `COINTOS_TEST_OPENCODE_BINARY` must name the actual binary, never the user's XDG wrapper. The fixture replaces HOME and every XDG directory and inherits no provider secrets.

`patches/opencode-v2.4.1-refresh-only-hook.patch` targets upstream tag `v2.4.1`, commit `6f0514052a3c859894ad01bb14cc14dda1e44b96`. It adds scoped `integration.method.refresh` through core, host and Effect/Promise adapters. The callback override preserves authorization, revocation and labeling; scope disposal reveals the original implementation. Core integration/plugin suites passed 42 tests, including login/revoke preservation and missing-method refusal. Plugin SDK typecheck passed. Core typecheck remains blocked by dependency-resolution errors in unmodified mime-types/prettier/script imports. No patched native executable has been built or installed.

`tests/scheduler/test_oauth_authority.py` covers eight-process single-flight, stale caches, account separation, enrollment replacement, in-flight CAS fencing, process death, uncertain failures, bounded lock waiting and secret-free CLI errors with fake tokens. These checks establish mechanisms, not live deployment or vendor acceptance.

Remaining gates: parent review; build and qualify the patched native/plugin combination; perform an all-consumer cutover and explicit enrollment without concurrent unpatched consumers. Ordinary login remains available through the preserved callback, but a newly connected token family requires enrollment before managed refresh. Live shared services and real tokens remain untouched until review.
