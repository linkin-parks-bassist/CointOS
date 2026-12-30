---
status: green
revised_at: "2026-12-30T11:48:05+00:00"
---

Install or update the standalone GTK4 desktop client with `scripts/install-desktop-hub` from the checkout in the desktop user environment. It needs system Python with PyGObject and GTK4. Launch **CointOS Hub** from Applications or `~/.local/bin/cointos-hub`. The installer copies the standalone script and installs the `org.cointos.Hub` desktop entry and icon under the user XDG data directory. It does not deploy services. `/usr/bin/python3 -m cointos.hub` runs the checkout directly. Both use the local dashboard on 127.0.0.1:4222. Only the selected conversation streams; refresh Overview manually. The client supports text sending with in-memory drafts and unchanged retries within the same session. For attachments use web chat. See [[how/does/the/desktop/hub/chat/work.md]] for routing.
