---
status: green
revised_at: "2026-12-03T00:42:32+00:00"
---

No custom OAuth authority or credential-delegation plugin is enabled. Managed workers use stock OpenCode's selected-credential copy and compare-and-swap reconciliation, as described in how/does/opencode/model/discovery/work.md. Those guards prevent stale overwrites; they do not serialize refreshes across isolated native databases.

The installed executable is official OpenCode 2.4.3, installed through `opencode upgrade 2.4.3`. Existing processes retain their loaded executable until replaced. Upstream 2.4.3 addresses ChatGPT account registration/reconnection; the credential implementation inspected across 2.4.1–2.4.4 does not resolve independently copied refresh credentials. The expired/revoked wording can represent `invalid_grant` and does not establish that David's sign-in expired.

David chose routing around unusable first responses. The router's approved alternative chain is consumed before any useful output or tool attempt; it does not require another credential service, patched native executable or plugin. how/does/the/model/router/recover/from/an/unusable/first/response.md owns that behavior.

The older `oauth_authority.py`, `plugins/oauth-authority` and refresh-only-hook patch are undeployed prototype evidence. They must not be treated as installed infrastructure. Native divergence is not approved; inspect official updates and supported APIs before considering patches.
