---
status: green
revised_at: "2026-12-03T02:13:10+00:00"
---

No custom OAuth authority or credential-delegation plugin is enabled. Managed workers copy the selected credential into isolated native databases and reconcile changes using compare-and-swap; how/does/opencode/model/discovery/work.md owns those mechanics. These guards prevent stale overwrites but do not coordinate concurrent refreshes across independent workers.

The installed executable is official OpenCode 2.4.3. Existing processes retain their loaded executable until replaced. The expired/revoked error can represent credential refusal and does not establish that David’s working ChatGPT sign-in expired.

David reports that fresh OpenCode sessions work and this failure occurs only in spawned ephemera. After stopping Akhe and Jesgus on 3 December 2026, read-only comparisons found their selected OpenAI credential IDs, revisions and complete values equal to the main OpenCode store; the shared access-token expiry was still in the future. No secret values were printed or recorded. This later snapshot cannot establish what credentials or cached state the failed requests used. A stale copy or refresh race is therefore a possible mechanism, not a verified cause of this occurrence.

First-response fallback, described in how/does/the/model/router/recover/from/an/unusable/first/response.md, handles failed startup without repairing OpenAI authentication. It must not be represented as preventing the sign-in failure. GitHub Copilot is work-only under global:how/to/use/github/copilot/with/opencode.md; falling back to it for AoE is a policy violation.

The root cause is unresolved because request-time credential identity and native state were not captured before recovery and shutdown. The next check is a controlled comparison of ordinary and managed native startup using the same selected account, binary and current credential, observing only credential identity/equality, expiry, selection and request outcome. Preserve existing working authentication and user holds. Native divergence is not approved; inspect supported APIs before considering patches. The older oauth_authority.py, plugins/oauth-authority and refresh-only-hook patch remain undeployed prototypes.
