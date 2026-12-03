---
status: green
revised_at: "2026-12-03T00:03:53+00:00"
---

CointOS supports credential delegation on stock OpenCode through `cointos_scheduler/native_credentials.py` and `native_credentials_plugin`. It does not require an OpenCode patch. The installed executable is official 2.4.3, upgraded with the normal `opencode upgrade 2.4.3` command. Existing processes retain their loaded executable until replaced.

Configure `native_credentials:{service_file,directory}` in the scheduler profile. `service_file` is the ordinary canonical OpenCode service record, including its loopback URL/password; only the controller reads it. Load `native_credentials_plugin` with `options:{role:"source"}` in ordinary OpenCode. Its authenticated native `cointos.credentials.resolve` RPC resolves the exact credential connection through stock `integration.connection.resolve`, retaining native login, refresh locking and persistence.

OpenAI direct-provider workers receive the same plugin with role `worker`. Workers remain isolated native sessions/databases. The worker replaces its unattended login implementation with a source-only instruction and delegates refresh to `POST /instances/ID/credential` using its own instance token. It never receives the source server administrator password. The controller freezes the selected credential ID/source/provider, verifies the cached client ID against that exact canonical account and validates the returned OAuth identity. Unconfigured providers, another account, another instance token and terminal executions cannot obtain credentials. Responses are no-store; errors expose no source secret or provider payload. Paused work stays paused.

Canonical resolution and selected-row seeding happen before native startup, preventing old copied credentials from refreshing during plugin initialization. Missing frozen accounts fail closed. Source failures retain work and refuse fallback to an independent worker refresh. Every live worker consuming the migrated account must load the delegating plugin; merely restarting the controller does not reload old Python workers. Preserve native sessions, completed effects and explicit holds during a quiet-worker cutover. Verify actual source RPC and worker startup before claiming deployment.

`tests/scheduler/test_native_credentials.py` covers selected-account enforcement, source-secret exclusion, HTTP authentication, stopped-execution refusal and secret-free errors. `test_native_credential_delegation.py` exercises two isolated stock native workers making eight concurrent resolutions: one source refresh and zero independent worker refreshes. Native harness, blocking-wait and direct-context fixtures also pass on official 2.4.3. These are generated-credential mechanism tests; live token rotation needs separate observation.

Upstream 2.4.3 fixes [ChatGPT account registration/reconnection](https://github.com/anomalyco/opencode/pull/64945). Its credential implementation is unchanged from 2.4.1; the native lock protects a shared database, not CointOS's previous independent copies. `invalid_grant` is translated into expired/revoked wording, which does not prove that the user's sign-in expired.

The older `oauth_authority.py`, `plugins/oauth-authority` and refresh-only-hook patch remain undeployed prototype evidence. They are not the supported delegation path and custom native patch deployment is not approved. David requires stock updates and supported APIs before considering native divergence.
