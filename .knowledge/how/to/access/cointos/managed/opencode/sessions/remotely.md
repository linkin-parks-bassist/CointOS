---
status: green
revised_at: "2026-12-02T21:51:56+00:00"
---

CointOS Scheduler gives each managed instance its own authenticated OpenCode `serve` process and isolated XDG stores. Pairing the ordinary personal OpenCode background service does not expose managed instances. Do not promise that `opencode pair --remote` includes them.

The existing native attachment is `cointos-scheduler attach INSTANCE --root STATE_ROOT`, which resolves the instance's current server and session and passes its password through the environment. Running that command through an authenticated remote terminal reaches the same managed conversation. The native-session viewer procedure owns attachment details.

A single browser/app pairing link covering all managed instances is not established. The installed 2.4.1 `pair` command has `--url` and `--remote` but no `--server` option; each worker runs `serve` on an ephemeral localhost port. A remote integration must resolve current worker endpoints and preserve instance authentication and storage boundaries across worker replacements. Next check: determine an authenticated gateway or upstream-supported multi-server registration path, then verify access against a disposable managed instance before publishing remote links.

Evidence: installed CLI help for `pair`, `serve`, and `machine add`; `cointos_scheduler/worker.py` environment and launch; `cointos_scheduler/viewer.py`; https://opencode.ai/docs/cli/web.
