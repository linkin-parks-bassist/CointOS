# Probe: in-app sudo approval in CointOS Hub Android

Date: 2026-12-30. Probe only: no code changes, no emulator launch.

## Verdict

Yes. In-app approval of a pending remote sudo request already exists in the CointOS Hub Android app and in the controller it talks to. It is not merely a dashboard feature.

The Android approval UI was added on 2026-12-28 in commit `bfd4fddd`, shipped in Hub 0.11 build 12 (`b66f5e67`), and is included in the currently published Hub 0.28 build 31 (`e09a2e45`). The live `cointel` controller is running code from after those commits, sudo enrollment is present and unlocked, and the required Telegram owner source is configured. A phone can approve a request today when the request is created on the remote path, the installed Hub is build 12 or newer, the app is open in the foreground, and the phone is signed in to Tailscale as the owner.

## What exists today

### Single approval authority

`cointos/sudo_auth.py` owns remote approvals in memory through `Approvals` (five-minute TTL). Every surface calls the same `Approvals.decide`/`decision` path, so the first decision wins and the other surfaces receive the receipt. Grants are not persisted, and a controller restart discards pending requests.

The surfaces are:

- Owner Telegram card with Approve/Deny callback buttons. The controller edits that card with the outcome, deciding surface and UTC time.
- Signed-in `/dashboard` **Authenticate** dialog (`/dashboard/authenticate`), protected by the dashboard session cookie and same-origin POST.
- Paired Android Hub through `/dashboard/chat/authenticate`, routed in `cointos/service.py:4637-4641` to `sudo_auth.decision` with actor `owner (Android Hub)`. `cointos/hub_channel.py` allowlists `authenticate` in its paired-route set. The route is inside the owner-only Tailscale Serve check and uses the one-use AES-GCM paired channel, so the APK stores no controller token.

### Android Hub implementation

`android/app/src/main/java/org/cointos/hub/Approvals.kt` implements `ApprovalLine`:

- It polls `authenticate?receipts=1` every three seconds while the activity lifecycle is `RESUMED` (lines 40-67).
- It shows **Review root access (N)** when pending requests exist; selecting it opens a dialog showing the controller's complete command, working directory and reason text, with **Approve**, **Deny**, and **Next** for multiple pending requests (lines 74-110).
- It posts `{id, approve}` back through `server.request("authenticate", body)` and shows the controller's result or the receipt from another surface (lines 84-96). Failures are turned into actionable access, version, network or timeout messages in `reviewHint()` (lines 24-31).
- `MainActivity.kt:124` renders `ApprovalLine(hub)` above the main content, so the pending review button appears on Home, Dashboard and Settings while the app is foregrounded.

`Server.request` uses the encrypted `pairedExchange` route in `Mailbox.kt`/`Channel.kt`. The response and request are framed by the controller's `hub_channel` protocol.

### Host request path

`~/.local/bin/cointos-sudo` launches `cointos/sudo_host.py` through `systemd-run --user`.

- `--enroll` stores the sudo password in the unlocked GNOME login keyring after local sudo validation. The controller, dashboard, Telegram and phone never receive the password.
- On a graphical desktop with `sudo-askpass`, the default path uses the local desktop password dialog and does not create a phone review.
- The remote review path is selected with `--remote --reason "why root is needed"` (or `COINTOS_SUDO_REMOTE=1`), or as a fallback when no desktop askpass is available and a reason is supplied. `sudo_host.py` then POSTs to the controller's authenticated `/sudo/request` and waits up to five minutes.
- After approval, `sudo_host.py` supplies the stored keyring credential to `sudo -kA`; command I/O and exit status pass through.

### Live and build evidence

- `~/Projects/CointOS/.local/state/cointos/cointel/hub-app/version.json` reports `versionCode: 31`, `versionName: "0.28"`, size `12063975`, SHA-256 `ef4a6d698fb9996a02c177802a65bdbd332748bfef6f6a35d6c872e2633ba514`.
- The published APK and the current Gradle debug APK both contain the compiled strings `Review root access (`, `Root access` and `Unexpected sudo review response. Check the Hub and controller versions.`
- The Android build report has `TEST-org.cointos.hub.ReviewTest.xml` with 2 tests, 0 failures, timestamp 2026-12-30T10:29:35Z. The tests verify the `authenticate?receipts=1` route, pending/receipt parsing, and error hints.
- `tests/cointos/test_sudo_auth.py` and `tests/cointos/test_sudo.py` ran during this probe: 9 passed. The Python test covers the Android paired channel decision, dashboard decision, Telegram callback decision, receipts, expiry and host execution after approval.
- `systemctl --user is-active cointos@cointel.service` is `active`; the service last entered active at 2026-12-30 13:36:12 AEDT, after the approval commits loaded.
- `~/.local/bin/cointos-sudo --status` reports `CointOS sudo enrolled; login keyring unlocked.`
- The live `cointelamateur.telegram` source is enabled, has one matching allowed user/chat, includes `callback_query` in its updates, and has a bot configured.

### Documentation state

`.knowledge/how/does/cointelamateur/request/sudo/via/askpass.md` documents the shared controller authority and explicitly includes the paired Android Hub. `.knowledge/how/to/pair/the/android/hub.md` documents the three-second foreground poll and error hints. `README.md` documents the Hub root-review poll in its Android Hub section. The older enrollment steps at `README.md:79` still name Telegram and dashboard Authenticate but omit the Android Hub; that is a documentation gap, not a missing integration.

## What is missing to approve a sudo request from the phone

Functionally, nothing is missing for foreground approval: the screen, poll, decision POST and controller authority are implemented and published. To make it work from a phone today:

1. The request must use the remote path. A request fulfilled by the desktop askpass dialog never appears in Hub.
2. The installed Hub must include the approval code (build 12 or newer; the published APK is build 31 / 0.28). The host probe could not inspect the phone's installed build because no emulator or device access was used.
3. The phone must connect through Tailscale as the configured owner, and the app must be open within the five-minute request TTL. The app only polls while its activity is `RESUMED`.

Gaps for reliable phone-only use:

- **Telegram is still mandatory for request creation.** `Approvals.request` requires the private owner Telegram source (single user matching chat, callback updates) and successfully sends a Telegram card before it waits. If Telegram delivery or source configuration fails, the request fails even though Android has a working decision endpoint. Hub can decide an existing request, but it cannot originate or keep one alive without Telegram. This prevents making Hub the sole approval channel after Telegram is removed.
- **No background review alert.** The Android app polls only in the foreground. There is no heads-up/background notification, alarm check or deep link for a pending root review; the existing message notification job does not watch sudo approvals. If the app is backgrounded or closed, the user will not see the request before the five-minute expiry unless they open Hub.
- **Enrollment remains host-terminal-only.** Storing the sudo credential requires a trusted interactive terminal and an unlocked keyring. That is intentional boundary behavior, not missing phone approval support; the phone should never handle the password.
- **Restart loses pending requests.** Because approvals are in-memory, a controller restart requires a fresh request. This is documented and deliberate.

## Rough effort estimate

- **Approve while Hub is open:** already implemented and published; zero new implementation. Verifying or updating an older installed phone build is minutes.
- **Close the phone-only gaps by making Telegram optional and adding a background alert:** roughly 1-2 developer-days total. Making Telegram notification optional and allowing requests without the Telegram source would likely take several hours to under a day, including owner-source policy and tests. Reusing the existing Android background-check/notification machinery to watch pending reviews and post a privacy-safe heads-up alert with tap-through, including alarm/Doze behavior and tests, would likely take about one day. True instant push is not available without adding a push transport; the current scheduled-check model can be late under Android power management.
