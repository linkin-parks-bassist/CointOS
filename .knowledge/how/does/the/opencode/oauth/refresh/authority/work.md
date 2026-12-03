---
status: green
revised_at: "2026-12-03T02:15:49+00:00"
---

No custom OAuth authority or credential-delegation plugin is enabled. Managed workers copy the selected credential into isolated native databases and reconcile changes using compare-and-swap; how/does/opencode/model/discovery/work.md owns those mechanics. These guards prevent stale overwrites but do not coordinate concurrent refreshes across independent workers.

The installed executable is official OpenCode 2.4.3. Existing processes retain their loaded executable until replaced. The expired/revoked error can represent credential refusal and does not establish that David's working ChatGPT sign-in expired.

The 3 December 2026 refusal is explained by a refresh race, confirmed from pre-repair state. At 13:05:57 the failed worker held the 12:02 credential generation whose access token expired at 13:02:47, while the AoE lead held the 12:52 generation (expiry 13:52:36) and kept completing OpenAI turns. The first refresh after 12:02 rotated the shared refresh secret, so the failing worker's refresh returned `invalid_grant`, surfaced as provider.auth. A later read that found every row equal describes the repaired state: canonical adopted the lead's newer row and 58 stale worker rows were synced before shutdown. Secret values were never printed.

First-response fallback, described in how/does/the/model/router/recover/from/an/unusable/first/response.md, handles failed startup without repairing OpenAI authentication. GitHub Copilot is work-only under global:how/to/use/github/copilot/with/opencode.md; falling back to it for AoE is a policy violation, and an allowlist fix is still owed.

Serialization of concurrent cross-database refresh remains unimplemented by design. `reconcile_credential` now adopts a stopped worker row strictly newer than canonical's current revision, so a rotated token is no longer stranded; recovery of an already-stranded generation is in the sidecar tree. Native divergence is not approved; inspect supported APIs before considering patches. The older oauth_authority.py, plugins/oauth-authority and refresh-only-hook patch remain undeployed prototypes.
