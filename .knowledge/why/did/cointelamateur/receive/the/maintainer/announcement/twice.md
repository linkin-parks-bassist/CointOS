---
status: green
revised_at: "2026-12-07T00:39:35+00:00"
---

One published message matched two inbox subscriptions for Cointelamateur: the canonical `messages.cointelamateur` subscription selected `agent.messages/message.sent` with `payload.to=cointelamateur`, while `events.9dafcb2a5716cda0d595c1d4bfa7921691e6676a3512469c903256868c2bef70` selected the same stream and recipient without a type filter. CointOS created and accepted a separate delivery for each subscription. The publisher did not issue the announcement twice.

The redundant `events.*` subscription is disabled through the administration API; the canonical message subscription remains enabled. Current matching therefore selects one inbox route. Delivery receipts for announcement event `evt_eb32c70156914d6494330360963d690d` and generated contact-check event `evt_f009d359e58d47cd92b88f4e04b2a9e8` establish the duplicate mechanism. For persistent identities, `subscribe_events` now selects the canonical inbox before looking for reusable wildcard subscriptions when the recipient filter, ACK policy and plain message route agree. Omitting the type or specifying `message.sent` selects the same inbox. A disabled wildcard alias stays disabled. Filtered, semantic and different-ACK subscriptions retain their independent delivery records. This creation rule does not merge historical receipts or disable pre-existing active subscriptions.

[[how/does/agent/messaging/work.md]] owns message publication and delivery semantics.
