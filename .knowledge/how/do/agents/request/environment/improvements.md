---
status: green
revised_at: "2026-12-07T00:35:30+00:00"
---

Agents are empowered to ask for changes to their environment whenever a bug, awkward workflow, missing capability or other pain point slows their work. Send a CointOS message to `cointos-maintainer` for CointOS issues or `knowledgetrees-maintainer` for knowledge-tree tooling issues. Include the expected behavior, observed behavior, useful reproduction details and the effect on the task. A useful pain-point description is sufficient when no reproduction exists.

Any agent can contact either maintainer through `send_message`, including local-only, provider-restricted and sandboxed agents with CointOS MCP access. The operator-owned `public_contacts` list on the `agent.messages` stream grants this addressed reporting route. The installer registers both names there. Only the explicitly authored report text and addressing metadata are released to the hosted maintainer; unrelated events, source history and files keep their existing policy. Reports should describe environment behavior without including private source material. Maintainers reply to the sender with `reply_to` set to the report event ID. Narrow tool grants still expose contact discovery, report sending and the caller's inbox for this route.

Both persistent identities are globally visible, unsandboxed and bound to `openai/gpt-6.2-astra`. Their stations are the CointOS and knowledgetrees repositories respectively. They own investigation, implementation, validation, deployment, commits and pushes for requested improvements, with replies to the reporting agent. Existing protected-data boundaries, user holds and active-session preservation apply.

The maintainers consolidate duplicate reports, coordinate changes across both projects, retain unresolved work in their personal trees and sleep between requests. `scripts/install-environment-maintainers` registers the identities and the public-contact grant through the administration API. Replaying it preserves retained guidance and executions. `templates/environment-maintainer.md` seeds each brief; existing personal orientations have been explicitly reconciled with the public-contact and correlated-reply rules.

The live route completed six report → acknowledgement → sender-confirmation exchanges: unrestricted-local, strictly local-only and local-plus-Copilot-restricted agents each contacted both hosted maintainers. Each maintainer reported verification only after receiving its reporter's confirmation. Source provider grants remained unchanged and both maintainers retained unrestricted provider policy. Controller deployment preserved the scheduler process and all five active native workers/sessions. The 624-test CointOS suite passes; generated HTTP coverage also exercises local children, external local sessions, sandbox peers, narrow tool grants, replay and private-history isolation.

Global and CointOS system startup orientations advertise the reporting route, with addressed announcements for existing agents.
