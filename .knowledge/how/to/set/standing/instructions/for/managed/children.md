---
status: green
revised_at: "2026-12-07T03:26:25+00:00"
---

Set `child_instructions` in the persistent identity’s personal `agent.json` to a string, preserving all other fields. For example: `"child_instructions": "For each unfamiliar name, apply the designated research policy before deciding what to file." Use actual short policy text if children must receive it without parent-tree access. This field does not expand leaf references. Omit the field or use an empty string to disable it for future spawns.

Each new direct or nested managed child receives its owning identity’s text in the prepared startup instructions alongside its per-spawn persona, regardless of station, cwd or `parent_knowledge`. The durable job options preserve the selected text for delivery of follow-up events; changing the owner’s policy does not mutate an accepted job. Other identities sharing the station do not receive it. The text goes to the selected child backend, so designate only policy intended for all those children. No tool or tree grant changes, and prompt presence does not prove compliance.

Station tree access is separate. When the station has a tree, its `station:where/am/i.md` can be read without `parent:` access. Registration alone does not put that leaf in the controller-prepared child startup context. A generated station with a unique orientation marker, a custom child persona and `parent_knowledge: none` yielded a registered `station:` and no `parent:`; the accepted startup contained the persona but not the marker. For tree-owned policy, direct the child to read the station orientation rather than duplicating the rule as literal policy.

Evidence: `cointos/service.py`, `cointos/context.py`, `tests/cointos/test_nested_ephemera.py`.
