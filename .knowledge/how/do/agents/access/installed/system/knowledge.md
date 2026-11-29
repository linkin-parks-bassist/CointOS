---
status: green
revised_at: "2026-11-26T16:30:22+11:00"
---

All persistent identities and ephemera automatically receive public documentation roots named agent-events and agent-runtime. No per-profile opt-in is needed. Their startup includes each available system orientation plus the resolved paths and knowledgetrees.read retrieval hints. Detailed implementation/specification answers stay in those trees instead of expanding every startup prompt.

Use the normal knowledgetrees MCP with named roots, for example knowledgetrees.read(address="agent-runtime:what/is/the/client/contract.md") or agent-events:what/is/a/station.md. The same MCP exposes personal local:, configured global: and granted parent: roots. agent-events exposes no duplicate knowledge operation tools. Private roots remain governed by configured filesystem and knowledge policy.

agent_runtime.system_knowledge.root() and agent_events.system_knowledge.root() locate the public roots. A source checkout uses its sole maintained .knowledge tree only when the adjacent pyproject.toml project.name exactly identifies that package and the resolved tree stays inside that checkout. Otherwise the resolver returns the installed package's knowledge_tree path. An unrelated site-packages/.knowledge or external symlink cannot become system documentation. Intentionally incomplete source-only copies may lack the packaged tree; callers expose missing optional documentation truthfully rather than adopting another tree.

Each repository's setup.py generates knowledge_tree during wheel construction from current canonical public Markdown leaves and removes stale generated assets first. Source distributions include the same public leaves. There is no maintained second source tree. Hidden metadata, scripts, external symlink leaves, private profiles and user knowledge are not packaged. Source edits are immediately available in editable checkouts; installed wheels refresh when rebuilt/reinstalled.

Evidence: both package system_knowledge.py modules, setup.py hooks and tests/test_system_knowledge.py; agent_events/knowledge.py and service.py own automatic bindings and startup orientations. Generated wheel rebuild/install checks establish byte parity and stale-file removal, fast resolver checks reject adjacent private trees and symlink escapes, and generated native-binding checks establish public-root registration. Actual actor public-root reads were verified without reading personal content.
