# Hub-only approval H2201 and reply routing H2203 — 2026-12-30

## What failed

`Approvals.request` required a private Telegram source with callbacks. It called the Bot API directly before waiting for a decision and edited the card afterwards, bypassing normal transport receipts. Hub already read the same pending request. The host askpass client was not the sender.

Separately, `reply` published every answer on `user.messages`. The profile’s Telegram outbox subscription therefore mirrored dashboard answer 146147 as Telegram message 2750 (receipt 146148). David’s complaint 146286 quoted 146228: a reply to worker message 146218 that the old handler addressed to `user`. It did not quote approval test reply 146279.

## Change and reproduction

The controller registers the request with its existing five-minute, single-decision authority. It publishes a generic alert to the cointelamateur Hub mailbox. Hub and signed-in dashboard fetch the command through authenticated review routes, so no command or grant enters that notification. There is no Telegram fallback. The controller still offers review if mailbox publication fails. Desktop askpass and host keyring execution are unchanged.

With enrollment in place, I ran `~/.local/bin/cointos-sudo --remote --agent 'CointOS Hub verification' --reason 'Verify Hub-only approval by printing the effective UID (test H2201)' /usr/bin/id -u`. The operator decided in Hub. The receipt identifies the interface, not the handset. I did not measure lock-screen display or use ADB.

`reply` now resolves an addressed `agent.messages` event to its publisher through the existing `send_message` permission checks. Use separate requests for different conversations. To reproduce, reply to one owner dashboard evt_ ID and one worker evt_ ID separately. Compare their event recipients, causation, Hub inbox membership and sink deliveries. The deployed `cointel` profile also has `enabled:false` on all three Telegram outbox subscriptions via `PATCH /subscriptions/<identity>.outbox`. That durable deployment setting stops proactive `user.messages` mirroring without disabling inbound polling. Explicit Telegram API calls and independent services are not blocked by this setting.

## Evidence

- `deploy.log`: controller-only maintenance windows for the sudo/dashboard change, worker routing and worker history projection.
- `prompt.json`: authorized `/dashboard/authenticate?receipts=1` pending snapshot and `chat.inbox` rows 146279 (dashboard reply) and 146285 (automatic sudo alert).
- `receipt.json`: matching request ID after the Android Hub decision at 11:01:48 UTC. `sudo.log` records stdout `0` and exit status 0.
- `routes.json`: selected live event metadata, subscription states and Hub inbox sequences. From 146276 through 146359 there were zero `telegram.message.delivered` events and zero Telegram sink deliveries. The controller journal from 22:01:04 AEDT through collection contained no `sendMessage` or `editMessageText` matches. Journal silence alone cannot exclude direct calls: the sudo HTTP test also intercepts the provider and asserts zero calls without any Telegram source. After worker routing deployed, 146354 reached the worker rather than the Hub inbox, while 146355 answered David via the mailbox.
- `projection.json`: after the final controller deployment, GET `/dashboard/chat/messages?to=<agent>&after=146295&before=146356` returned 146354 on the worker page only, while 146355 appeared in the owner’s cointelamateur chat. Other peer activity remains inspectable.
- `targeted.log`: `.venv/bin/pytest -q -m '' tests/cointos/test_{sudo*,telegram*,chat*,mcp*}.py --disable-warnings --tb=short` includes the enabled-outbox dashboard regression, worker retry and mixed-conversation tests.
- `tests.log`: default `tests/cointos` suite summary before the final projection edit with the unrelated bootstrap comparison failure. The hash of the bundled file at the recorded base commit equals the working file, but differs from the external canonical procedure. The environment maintainer was notified.
- `final.log` and `timings.log`: after independent bootstrap sync 144ee3b6, both final default-suite runs passed 897 tests with 11 deselected. The default command still exits 1 because tests/conftest.py:156–158 enforces a 0.1 s quick-test budget. The timing log identifies overruns including chat concurrency. The focused suite above used an empty marker expression and exited 0.
