---
status: green
revised_at: "2026-12-09T00:47:07+00:00"
---

Unsandboxed CointOS workers whose station has forbidden roots run inside `cointos_scheduler/confinement.py` `bwrap_command` (`--unshare-user --unshare-pid --dev-bind / /`). Inside that private PID/user namespace, bare `systemctl --user` fails with `Failed to connect to bus: No data available` (`ENODATA`).

To reach the operator's real user systemd manager directly from a forbidden-roots-confined worker (without weakening forbidden-root masking or needing an extra helper daemon), pass `--machine=<user>@.host`:

```bash
systemctl --user --machine="$(id -un)@.host" show <unit>.service -p MainPID,ActiveState,SubState,ExecMainStartTimestamp
systemctl --user --machine="$(id -un)@.host" restart <unit>.service
```

This works for unsandboxed stations with ordinary user permissions (such as persistent environment maintainers); air-gapped `bwrap-airgap` or container sandboxes remain isolated.
