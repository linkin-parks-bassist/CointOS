---
status: green
revised_at: "2027-01-02T06:18:57+00:00"
---

Non-sandboxed scheduler instances set `TMPDIR` via `cointos_scheduler/worker.py:instance_tmpdir(directory)` to a short symlink (`<= 50` UTF-8 bytes) under a verified mode-`0700`, current-UID-owned directory (preferring `$XDG_RUNTIME_DIR/ctmp/<12-hex-sha256>`, falling back to `/tmp/ctmp-<uid>/<12-hex>` when `XDG_RUNTIME_DIR` is absent or too long, and refusing symlinks or foreign-owned directories) pointing to `<instance>/tmp`.

All temporary files still reside inside `<instance>/tmp`, preserving per-instance isolation and retention while keeping Unix domain socket paths (such as headless Chrome's `$TMPDIR/com.google.Chrome.XXXXXX/SingletonSocket`) safely below Linux's 108-byte `sockaddr_un.sun_path` limit. For `filesystem_roots`-confined stations, `worker.launch` includes the symlink parent in Landlock `read_trees`. `cointos_scheduler/retention.py:purge()` calls `worker.cleanup_instance_tmpdir(folder)` when purging retired instances.

Sandboxed stations (`bwrap-airgap` and `container`) skip host alias allocation and receive `TMPDIR=/tmp` via `worker.environment()` and `sandbox.scrubbed_env()`. Private sessions (`private_session.py`) already use short `/dev/shm/cointos-private-*/tmp` paths. Evidence: `cointos_scheduler/worker.py`, `cointos_scheduler/sandbox.py`, `cointos_scheduler/retention.py`, and `tests/scheduler/test_instance_tmpdir.py`.

Pass `TMPDIR` verbatim to tools that create Unix domain sockets (such as headless Chrome); never canonicalize it with `realpath`, because the resolved `<instance>/tmp` target can exceed ~100 bytes and reintroduce `sockaddr_un` length failures.
