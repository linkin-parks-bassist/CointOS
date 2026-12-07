---
status: green
revised_at: "2026-12-07T00:25:49+00:00"
---

`tests/cointos/test_knowledge_resilience.py` supplies a fake kt executable for controlled missing-leaf, cache and recovery scenarios. Its `open_leaf` resolves an unqualified inline against the containing leaf's root, matching real kt semantics. Explicit root qualifiers still select their declared roots. A system orientation can therefore inline another system leaf without accidentally looking for it in the test agent's personal tree.

This fixture is not the production parser. The startup resilience suite exercises it against the installed system orientations, while ordinary startup/integration tests also use real kt. Adding a system inline must not require copying that public leaf into each generated personal tree.
