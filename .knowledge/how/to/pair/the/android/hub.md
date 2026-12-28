---
status: green
revised_at: "2026-12-28T00:45:33+00:00"
---

From a trusted terminal in ~/Projects/CointOS run `.venv/bin/python -m cointos.hub_channel pair` and enter the 43-character key directly in Android Hub → Server. Never put the key in chat, logs or agent input. The default is cointel; --root selects a profile state directory. Run the same command with revoke to delete the host key and prevent new authenticated requests. Rotate by revoking and pairing again. Settings → Server also opens enrollment. A successful challenge alone does not prove enrollment: the profile must have hub-device.key and the phone must have the matching origin key. An older installation without the updater or a phone without a pairing can sideload the verified signed APK through owner-only Serve at /dashboard/chat/app/download. One phone per profile. Existing in-flight requests may complete.

Hub 0.10 imports the 256-bit secret into Android Keystore per HTTPS origin. The controller keeps hub-device.key mode 0600. The paired phone is an operator: in addition to chat, files, overview, rates and OTA it can review pending sudo commands and read retained transcripts, delegate tasks, control agents and schedules, switch models and tune scheduler settings. Only use trusted builds on trusted devices. Verify initial APK provenance independently because the debug signing key is public.

cointos/hub_channel.py and Android Channel.kt use an encrypted request header and authenticated, indexed AES-GCM records through /dashboard/chat/paired inside owner-only Tailscale Serve. A single-use 60-second challenge and the random header nonce bind the request and response. A terminal empty record detects truncation. Restart invalidates outstanding challenges. Native requests never fall back to plaintext. README specifies the framing. Tests cover interoperability, tampering, replay, revocation and multi-record attachments.

This protects native payloads from transport inspection and modification. Timing and size remain visible. The controller sees plaintext for delivery. Compromised endpoints and later key disclosure are outside the guarantee: there is no forward secrecy. The independent browser preview still relies on Tailscale/HTTPS and grants chat access to the configured login. It cannot access sudo reviews or transcripts. Telegram remains independent. This protocol awaits independent review.
