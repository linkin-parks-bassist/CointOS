---
status: green
revised_at: "2026-12-05T01:56:14+00:00"
---

A dedicated `cointos.telegram` sink subscribes to `telegram.message` on the Coin’s inbox stream. Set `acknowledge_source` to the Telegram source ID and configure that bot’s credentials, `chat_id` and `user_id`. For a bound message from that user, the durable outbox sets a 👍 reaction on the original message independently of model generation. Repeating the same operation sets the same reaction. Health-sidecar messages, edits, and messages from other chats or senders are excluded. Leave `receipt_stream` unset on this sink so the reaction does not create another agent input. The Coin handles substantive replies through its normal messaging path.

In the live `cointel` profile, Amateur, Personal and Professional each have a dedicated `<identity>.telegram.ack` sink and subscription. Check the matching outbox delivery for Telegram acceptance if a reaction is absent. The receipt can arrive while the Coin is waiting for inference or working through a prior turn.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m unittest tests.cointos.test_transport_recovery
```
