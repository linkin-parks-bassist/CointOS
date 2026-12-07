---
status: green
revised_at: "2026-12-07T00:03:17+00:00"
---

No. `wait_for_events` wakes on admitted CointOS events, including matching stream events and addressed parent messages. Ordinary background shell completion produces no CointOS event. A waiter relying on that completion remains suspended until another qualifying event arrives.

Workers running long commands should keep them within a foreground tool call or observe their process and log through bounded checks. A parent can wake a blocked waiter with `send_message`. See [[how/do/ephemeral/jobs/wait/for/events/and/complete.md]] for the admission and wait contract.

The wait contract and retained shell-completion incident establish this limitation; no automatic shell-completion event bridge is configured.
