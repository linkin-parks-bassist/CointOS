---
status: green
revised_at: "2027-01-01T00:08:02+00:00"
---

Long-lived `cointos.trial tui` processes can keep an older `cointos_scheduler.viewer.attach` loaded across OpenCode client replacements. Before 47d3129b it set only `XDG_STATE_HOME` to the instance's `viewer-state`, so CLI update checks from the direct binary bypassed the personal wrapper and appended to `~/.local/share/opencode/log/opencode.log` with the default cache `~/.cache/opencode`. Fresh supervisors also set `viewer-data` and `viewer-cache`. Worker servers and their PTYs use separate instance XDG roots; the personal launcher and web service use `opencode2`.

On halomit the last such writers were two pre-47d3129b supervisors started Dec 24 and 25; their scopes were stopped 2027-01-01. All three legacy directories (`~/.local/share/opencode` (3.3 GB), `~/.local/state/opencode` and `~/.cache/opencode`) were removed that day once `cointos_scheduler/provider_budget.py:model_catalog` was repointed to read only a configured `xdg_cache_home` and the opencode2 XDG cache (`~/.cache/opencode2/opencode/models.json`, seeded from the legacy catalog). No legacy OpenCode XDG directories remain on halomit.

To identify intermittent writers, match each recent log run ID to its "cli starting" server port, then match that port to the client and its supervisor in `systemctl --user status --lines=0`. Compare scope start times against the isolation change; ten-minute update checks need no persistent log descriptor. A worker's private PID namespace cannot exclude host holders, so check host-wide descriptors, mappings, working directories and XDG environments, and observe the log across a full update interval before removal.

Evidence: `cointos_scheduler/viewer.py`, `worker.py`, `discovery.py`, `scripts/dictation/opencode` and `tests/scheduler/test_viewer_follow.py`.
