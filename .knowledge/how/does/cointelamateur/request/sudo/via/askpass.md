---
status: green
revised_at: "2026-12-27T23:30:30+00:00"
---

Cointelamateur uses `~/.local/bin/cointos-sudo --reason "why root is needed" COMMAND [ARG ...]` for privileged actions within David’s explicit requests. Announce the specific action through the user-facing channel first. Batch related work where appropriate. The host command runs outside the normal worker’s filesystem masks. Telegram and dashboard reviewers see the entire argument vector and working directory, so never put secrets in them. A script path does not attest to its contents.

David enrolls once with `~/.local/bin/cointos-sudo --enroll` from a trusted interactive halomit terminal (SSH with a TTY works) with the default GNOME keyring unlocked. The terminal verifies the password via sudo and stores it through Secret Service. Use `--status` to check or `--forget` to remove it. Other processes with access to the unlocked keyring can read this credential. This mechanism assumes a trusted OS account. Never request or pass a password via chat, browser, agent input or files.

The CLI uses systemd-run --user to run cointos/sudo_host.py on the host. An authenticated POST /sudo/request waits for cointos/sudo_auth.py Approvals, the controller’s single in-memory authority. David taps Approve or Deny in the private cointelamateur Telegram chat within five minutes or uses Authenticate in a signed-in dashboard (`cointos-dashboard --profile cointel`). The host supplies the cointelamateur label and required single-line reason. Legacy requests without a reason show that omission. The controller edits the original Telegram card to show the outcome, channel and UTC time. The existing source poller passes owner callbacks directly to Approvals before event publication. Lost acknowledgement, duplicate taps and competing decisions cannot grant a second execution. Expiry or controller replacement requires a fresh request. A positive response lets the waiting client exec sudo -kA with literal arguments and the host helper as askpass. Normal command I/O and exit status pass through. Report failures rather than retrying prompts.

tests/cointos/test_sudo*.py covers host dispatch, source callbacks, dashboard decisions and fail-closed transitions. Actual elevated execution requires enrollment.
