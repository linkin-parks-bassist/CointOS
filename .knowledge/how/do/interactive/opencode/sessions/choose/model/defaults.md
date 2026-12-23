---
status: green
revised_at: "2026-12-23T02:04:56+00:00"
---

Interactive model selection belongs to the native client. The ordinary launcher in `scripts/dictation/opencode` passes per-launch `OPENCODE_CONFIG_CONTENT` through both fresh TUI session creation and attachment. Installing the scheduler provider leaves the ordinary configured model in control. Private launches instead set both model and small_model to `runtime-local/default` and discard inline config overrides. Autonomous child routing does not select either client’s default.

Run `.venv/bin/pytest -o addopts='' -p no:cacheprovider tests/scheduler/test_local_client.py` to check this boundary. A pseudo-terminal fixture checks fresh launcher arguments and override propagation. Real OpenCode standalone runs without model flags exercise ordinary and private defaults against generated loopback responses, checking the requested model and credential. These checks do not predict native last-used selection for an unconfigured or resumed TUI.
