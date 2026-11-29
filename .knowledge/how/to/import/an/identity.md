---
status: green
revised_at: "2026-11-25T16:56:42+11:00"
---

Use the portable agent-events.bundle.v1 interface rather than rebuilding an identity in a source-specific agent loop. bundles.py validates station/backend locality, scoped event-history policy, explicit matching controller tool-provider bindings, source/stream/sink references and historical event structure. GET runtime /capabilities must declare context-v1 and uniform input protocol2; import refuses an incompatible runtime.

POST /imports/check validates without registering an agent. POST /imports stages an identity/station, imports historical events without creating wake deliveries, seeds source cursors and stores a receipt. Sources and sinks stay disabled; provider effect calls are blocked while staged. POST /imports/ID/activate transfers them to active operation. Historical entries have stable operation IDs, so identical repeated imports do not duplicate them or replay old messages/tools. A conflicting record refuses rather than silently changing history. Registration writes agent.json and personal startup leaves. Changing staged startup/persona requires explicit KT reconciliation; a reimport cannot silently overwrite existing private guidance.

Source-format adapters produce this bundle through file reads and contain no source-runtime imports. importers/cointos.py handles a one-user Coin archive, replacing old management tools with the new agent system and translating user/assistant conversation entries into received/delivered historical events. It refuses unsupported multi-conversation state, pending inputs/requests/wakes/follow-ups/notifications, incomplete archives and standing attachment routes instead of dropping work. examples/export_identity.py writes a private bundle without printing conversation content or bot credentials.

Native transcript import is a separate runtime compatibility operation, not the event-history mechanism. tests/test_events.py verifies validation without mutation, historical ingestion without wakes, staged cursor/source state and explicit activation.
