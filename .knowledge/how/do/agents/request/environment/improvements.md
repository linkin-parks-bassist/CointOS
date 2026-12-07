---
status: green
revised_at: "2026-12-07T00:05:58+00:00"
---

Agents are empowered to ask for changes to their environment whenever a bug, awkward workflow, missing capability or other pain point slows their work. Send a CointOS message to `cointos-maintainer` for CointOS issues or `knowledgetrees-maintainer` for knowledge-tree tooling issues. Include the expected behavior, observed behavior, useful reproduction details and the effect on the task. A useful pain-point description is sufficient when no reproduction exists.

Both persistent identities are globally visible, unsandboxed and bound to `openai/gpt-6.2-astra`. Their stations are the CointOS and knowledgetrees repositories respectively. They own investigation, implementation, validation, deployment, commits and pushes for requested improvements, with replies to the reporting agent. Existing protected-data boundaries, user holds and active-session preservation apply.

The maintainers should consolidate duplicate reports and coordinate changes that cross both projects. They retain unresolved work in their personal trees and sleep between requests. Agent startup guidance and live announcements advertise these entry points. `scripts/install-environment-maintainers` registers both identities through the existing administration API; rerunning it preserves their retained personal guidance and executions. `templates/environment-maintainer.md` seeds each standing brief. Existing personal guidance must be reconciled explicitly when changing the template. Both identities passed live shell, station, model and knowledge-MCP readiness checks and replied through durable messaging. The global and CointOS system orientations advertise this route for future startup, and existing active agents received addressed announcements.
