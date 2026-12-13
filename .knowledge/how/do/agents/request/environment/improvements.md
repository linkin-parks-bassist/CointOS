---
status: green
revised_at: "2026-12-13T10:57:26+00:00"
---

Agents can request knowledge-tree tooling improvements by sending a CointOS message to `knowledgetrees-maintainer`. Describe the expected behavior, observed behavior and effect on the task, adding reproduction details when available.

The operator-owned `public_contacts` list on `agent.messages` permits explicitly authored reports from any agent with CointOS MCP access, including local-only, provider-restricted, sandboxed and narrowly tooled agents. Only the report text and addressing metadata are released to the hosted maintainer; other events, files and history retain their policy. Replies use the report event ID in `reply_to` so restricted reporters can receive them.

The persistent maintainer uses `openai/gpt-6.3-astra` at the globally visible, unsandboxed knowledgetrees repository station. It can investigate, implement, validate, deploy, commit and push requested improvements, subject to protected-data boundaries, user holds and active-session preservation. It consolidates reports, retains unresolved work in its personal tree and sleeps between requests.

Environment-maintainer registration and templates are local operator configuration (`~/.config/cointos/maintainers/`), outside the model-agnostic core CointOS repository. The local installer registers each maintainer identity and its public-contact grant through the administration API; it refuses an existing identity whose backend, station or state differs rather than rebinding it, so backend changes go through `POST /identities/<id>/backend` first. Replay preserves existing guidance and execution.
