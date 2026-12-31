---
status: green
revised_at: "2026-12-31T22:06:43+00:00"
---

A popup's long-lived `cointos.trial tui` process can keep an older `cointos_scheduler.viewer.attach` loaded across OpenCode client replacements. Before 47d3129b it set only `XDG_STATE_HOME` to the instance's `viewer-state`. With no data or cache override, the direct binary bypasses the personal wrapper, so CLI update checks append to `~/.local/share/opencode/log/opencode.log` and the default cache is `~/.cache/opencode`. Fresh supervisors set `viewer-data` and `viewer-cache` too. A client reconnect alone does not reload Python. Worker servers and their PTYs use separate instance XDG roots; the personal launcher and web service use `opencode2`.

To identify intermittent writers, match each recent log run ID to its “cli starting” server port, then match that port to the client and its supervisor in `systemctl --user status --lines=0`. Compare the scope start time with the isolation change. On halomit the Dec 24 and 25 supervisors account for runs 0d8fac3b and 7857d09e respectively. Their ten-minute checks need no persistent log descriptor.

Before removal, check host-wide descriptors, mappings, working directories and XDG environments, because a worker's private PID namespace cannot exclude host holders. Check the log across a full update interval after old supervisors exit. Preserve the offline catalog: `cointos_scheduler/provider_budget.py:model_catalog` tries the configured cache and `opencode2` before falling back to `~/.cache/opencode/models.json` if online lookup fails. The fallback reads rather than writes.

Evidence: `cointos_scheduler/viewer.py`, `worker.py`, `discovery.py`, `scripts/dictation/opencode` and `tests/scheduler/test_viewer_follow.py`.
