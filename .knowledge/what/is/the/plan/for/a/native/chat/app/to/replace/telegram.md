---
status: green
revised_at: "2026-12-15T23:19:55+00:00"
---

David wants to replace Telegram as his everyday client with a native-feeling phone and desktop app. Telegram stays usable in parallel throughout rollout.

David wants a ChatGPT-style conversation with each persistent agent and recursively nested job, tree navigation, dashboard graphs and scheduled events, and Android notifications. Hosted models may assist development. General remote access requires Tailscale and end-to-end encryption. David’s own tailnet identity may preview chat over HTTPS before device pairing and application-layer encryption, provided the preview never forwards dashboard administration.

## One conversation system

Every frontend plugs into one opaque messaging abstraction. David and agents are addressable participants. Human chats, recursive job conversations and agent-to-agent exchanges use the same send, reply, history and resume operations. Only adapters know about mailboxes, Telegram IDs or future transports. The service owns authorization, address resolution, ordering and durable publication. Clients render projections and keep drafts and cursors. They never infer delivery from acceptance.

Use an opaque logical address, stable client operation ID, sender derived from credentials, recipient, body, optional reply event ID, server sequence and timestamp. A retry returns the original event. Preserve provider restrictions, parentage, holds and retention. The reply route belongs to the conversation. Never broadcast a private reply across adapters. Telegram can retain its own handling and escalation rules until an adapter proves equivalent semantics.

## Local slice

The responsive page at `/dashboard/chat` uses dashboard authorization and requires loopback requests and same-origin writes. It adds no listener. `GET /dashboard/chat/agents` returns persistent roots and non-deleted jobs with immediate parent links and stable origin IDs. `GET /dashboard/chat/messages?to=ID&after=SEQ` projects the latest 100 matching `message.sent` events across replacements, including agent exchanges and outgoing user messages. It excludes model transcripts and Telegram updates. The visible page polls every four seconds. Drafts and retry IDs live in memory.

`POST /dashboard/chat/messages` accepts `{id,to,text}` and returns the accepted event ID. The service publishes to `agent.messages` as `mailbox:dashboard-chat`. The delivery brief tells agents to answer via `send_message` to that mailbox. Existing grants and sandbox rules still apply. The operator can see replies without creating Telegram sends. `tests/cointos/test_chat.py` covers authorization, nested routing, replies and replay across replacement.

## Remaining phases and acceptance

1. Extract the common interface behind the projection. Add cursor paging and resumable SSE with sequence deduplication and HTTP catch-up after gaps. Test replacement, expired history, concurrent devices and offline retries. Keep transcript streaming separately permissioned. Map Telegram only after testing reply correlation and duplicate suppression.
2. Pair a device locally using an expiring single-use QR challenge and explicit host confirmation. Pin the host key and bind a revocable chat-only credential. Restrict ingress to approved Tailscale peers. Require HTTPS and reviewed end-to-end encryption from device to trusted host agent gateway before remote rollout. Use an audited authenticated protocol such as Noise IK with device keys in OS secure storage, fresh session keys and replay protection. The host sees plaintext for agent delivery. Test revocation, key rotation and a hostile relay. Never forward dashboard administration or expose public listeners.
3. Share responsive UI across desktop and Android. Start with installable web assets and choose an Android wrapper for keystore and notification integration. Keep message contents out of push notifications and offline caches. Reuse dashboard graphs and system health, with scheduled events grouped by next run, owner and last outcome.
