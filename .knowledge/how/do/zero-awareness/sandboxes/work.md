---
status: green
revised_at: "2026-11-29T22:16:52+11:00"
---

Setting a `sandbox` object on a station isolates untrusted or externally-facing agents (such as Slack/Zulip bots) so they have no awareness of the host machine, user identity, or CointOS itself.

`agent_runtime/sandbox.py` supports two modes: `bwrap-airgap` (rootless bubblewrap with `--unshare-net`, `--unshare-pid`, `--unshare-uts`, `--hostname sandbox`, `--cap-drop ALL`, empty `/home`, workspace bound at neutral `/workspace`, instance state at `/state`) and `container` (rootless Podman with `--network=none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, memory/CPU/PID limits). Optional `ro_mounts` bind read-only host data (such as channel archives) at explicit container paths, and `inference_socket_dir` mounts an inference socket directory read-only at `/run/inference`.

Zero-awareness isolation is enforced across layers: `worker.py` strips host desktop/SSH/user/hostname environment variables and narrows tools/MCP servers; `agent_events/service.py` (`station_binding`) omits `global_tree`, `cointos:` system trees (unless `expose_system_knowledge: true`), and host MCP servers (unless listed in `allow_mcp`); `agent_events/knowledge.py` emits neutral `/workspace` startup context without host or user names; and `send_message` enforces bidirectional `allowed_peers` checks, returning `recipient is unavailable` for any outside identity.

Evidence: `agent_runtime/sandbox.py`, `agent_runtime/worker.py`, `agent_events/service.py`, `agent_events/knowledge.py`; `tests/runtime/test_sandbox.py` and `tests/events/test_scheduled_ephemera_and_sources.py`.
