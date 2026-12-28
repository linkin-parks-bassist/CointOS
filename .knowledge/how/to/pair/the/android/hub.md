---
status: green
revised_at: "2026-12-28T01:15:01+00:00"
---

Connect Tailscale as the configured owner and open Android Hub 0.11 or later. Agents loads automatically at https://halomit.tail4e6fb2.ts.net. Settings → Server offers diagnosis, a custom HTTPS origin and a pinned address switch that retains the certificate hostname. Settings also shows the build and Check now. For a fresh install or an older unpaired app, open https://halomit.tail4e6fb2.ts.net/dashboard/chat/app/download on the phone and install once. Verify the APK independently because the debug signer is public. An older client with a matching legacy key can still fetch the upgrade.

The authority is the configured Tailscale login. Treat every device and client with that access as an operator capable of reviewing sudo commands, reading transcripts, controlling agents and changing scheduler settings. Remove lost devices from Tailscale. The APK conveys no credential. Browser chat has no direct operator routes, but any client under the same identity can speak the native protocol. Telegram remains separate.

Both legs pass cointos/chat.py preview checks on the tailscaled Unix socket, including exact owner, HTTPS host and no Funnel. POST requires matching Origin. Channel.kt requests X-Hub-Channel: session on GET /dashboard/chat/paired. The controller returns a 32-byte one-use challenge and a fresh 32-byte key over HTTPS, with no persistent enrollment. cointos/hub_channel.py consumes the challenge within 60 seconds. Indexed AES-GCM records bind the request and response, including files and OTA, to the challenge and header nonce. README specifies the framing. The protocol trusts the TLS terminator, which sees the session key. There is no separate identity or confidentiality guarantee against that endpoint. A headerless GET exists for legacy clients using hub-device.key. Removing that file only affects legacy exchanges.
