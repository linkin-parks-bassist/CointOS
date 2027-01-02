---
status: green
revised_at: "2027-01-02T13:41:58+00:00"
---

Install or update the Compose Multiplatform Linux Desktop Hub launcher with `scripts/install-desktop-hub` from the repository root. It installs `~/.local/bin/cointos-hub` (wrapping `scripts/cointos-hub-desktop`) along with the `org.cointos.Hub` desktop entry and icon under the user XDG data directory. It does not deploy or restart CointOS services.

Launch **CointOS Hub** from Applications, `~/.local/bin/cointos-hub`, or directly from the checkout with `scripts/cointos-hub-desktop [URL]`. By default it connects to loopback `http://127.0.0.1:4222` (override via CLI argument, `COINTOS_HUB_URL`, or saved settings in `~/.config/cointos/hub-desktop.properties`).

Desktop Hub shares its UI, conversation cache (`~/.cache/cointos-hub/`), live throughput charts, hardware gauges, Gofer transcript viewer and voice dictation with Android Hub. Voice dictation uses `javax.sound.sampled` (16 kHz mono 16-bit PCM) against `/dashboard/chat/dictate`; background message and alarm alerts use `notify-send` when available. See [[how/does/the/desktop/hub/map/cointos/features.md]] for routes.
