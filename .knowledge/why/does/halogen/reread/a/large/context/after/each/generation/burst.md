---
status: green
revised_at: "2026-11-26T00:59:40+11:00"
---

Halogen's cache rereads have two mechanisms: a guard counted fresh input against its old-tail replay allowance, and the scheduler discarded a useful prompt boundary when only the generated tail changed.

The deployed guard measures missing old tokens as max(0, held-cache), not len(ids)-cache. A full fresh read chunk plus one missing old token previously discarded the entire lane. Numeric live evidence showed retained 40,937 of 40,938 followed by restored 0 for a 42,283-token prompt. Generated tests reproduce that boundary and retain visible Lost for genuinely large missing prefixes; exact forced one-token native replay is not independently qualified.

The frontend retains the latest successful prefill token vector separately from its generation tail and requests independent replaceable handles. When target tokens are provided to select, it returns the longest complete retained vector that is an exact target prefix. backend_halogen.select_prefix and backend_native.select carry that capability; lanes.switch supplies the incoming vector. Other backends retain ordinary selection. The engine still validates physical reuse, so an unavailable hint is not authority to fabricate KV state.

Track every requested handle through replacement/retirement rather than relying on the optional native kept counter; releasing an unkept handle is harmless. GEN 0 reports kept_tokens:0 here, which is not sufficient to infer absence of usable prompt state. Replacing a tail leaves the prompt handle independent, and owner retirement releases both. No disk snapshots or conversation diagnostics are added.

Native generated qualification passed with interleaved 40,000- and 36,000-token contexts, 64-token generation tails and deliberate tail edits. Both prompt vectors were selected and physically reused: cache_tokens were 40,000 and 36,000, only 57 suffix tokens were reread, taking approximately 0.21 seconds each. This qualifies those two contexts and edits, not arbitrary concurrency or all near-tail patterns. Hardware evidence and scripts are /tmp/agent-soak-20261126/prompt-prefix-selection-qualification.json and qualify-prompt-selection.py. Scripted tests/test_backend_halogen.py and test_resident_switch.py cover ownership, replacement, exact-prefix selection and backend compatibility.

The 262,144-position pool and 131,072-token per-request limit remain. Native cache state is volatile; full histories own correctness. Assisted idle backend resets load the frontend and intentionally empty KV state; exclude their first cold reads from unnecessary-prefill claims. The speculation-counter forwarding is loaded, with native counts now observed. Sustained ordinary-agent prefill and expected decode-floor qualification remain separate ongoing work. Historical evidence remains under ~/.local/state/halogen-trial/.
