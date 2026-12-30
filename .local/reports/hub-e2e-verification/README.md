# HubOTA34 → live CointOS owner channel, 30 Dec 2026 (AEDT)

The read-only API 34 AVD on 5584 connected through the host's Tailscale route to the standard HTTPS owner endpoint. A fresh install opened this verification job’s own conversation via the notification deep link. I used the Android composer and Send button for each labeled fixture. A separate headless Chrome session opened `/dashboard/chat?to=<job>` on the same live server. Its rendered articles are `dashboard-*.png`. History extracts retain event IDs but omit attachment URLs. The tests used no mock controller or copied session credentials.

## Text

Published 0.28 build 31 (APK SHA-256 `ef4a6d698fb9996a02c177802a65bdbd332748bfef6f6a35d6c872e2633ba514`) sent 01. Android `fda23c715d4226fdb9bc6af7849cd0c562d7ea8c` (debug SHA-256 `3c190ad968dbcddde426f3926119bed920997c1e4c8a75f33c5e3f41de1452b9`) sent 02. Android input dropped the first D in 02 before submission; both clients displayed the submitted string. Neither ordinary send failed. The supplied PNG (SHA-256 `01155a35186ba5a230b708807f652d4d4a3811a99560c88ea91c0ebc2c066183`) shows a composer below links, without the reported 403 dialog or pink banner. It cannot establish the phone’s failure cause.

## Sudo

I ran `cointos-sudo --remote --reason <test reason> /usr/bin/id -u`. The first request returned UID 0, but the emulator showed “Expired or already answered”, so this was not proof of emulator approval. On the second request I matched the command and unique reason in the dialog before tapping Approve. `command2.png`, `decision2.png` and `sudo2.log` show the request, Approved result and UID 0 with exit 0. A third request was reserved for David. The emulator passively displayed the Android Hub approval receipt at 10:54:21 UTC (`phone-receipt.png`), and the host returned UID 0 (`phone.log`). The receipt identifies the surface rather than a device serial.

## Controlled 403 and recovery

On base `ead0f252ca6742e12ab156e2922757d2490995ca` I temporarily delayed only the first message after the live session GET by 62 seconds (`delay-fixture.patch`). I logged outer HTTP status without session material. The server gives challenges 60 seconds. The pre-fix test also spanned a controller restart at 21:54:46. The real POST returned 403 (`expired.log`); Android displayed Access denied and restored draft 05 (`expired.png`). Dashboard history contains no 05. The test did not simulate a server response.

The same delay with the fix and no further restart produced 403 at 21:56:43.091 followed by 200 at 21:56:43.136 (`recovery.log`). The dashboard rendered one 06 event, sequence 146116. The code retries only an outer POST rejection during message submission. A new GET supplies a new one-use session; the message ID stays fixed. A denied GET, encrypted denial, or second rejection still fails. This does not retry file uploads or approve sudo commands. The change addresses a demonstrated stale challenge, not every possible 403.

## Files and images

The Android document picker supplied 03 (TXT) and 04 (PNG) to the pre-deployment controller. Both downloads matched the local originals, but that controller omitted hashes from history. After deployment I installed the fix without delay or logging instrumentation (`final-apk.sha256`) and repeated the sends as 07 (PNG) and 08 (TXT). The controller labeled TXT as application/octet-stream. `read_attachment` on each addressed event produced byte-for-byte copies (`agent-receive.sha256`). I replied to 07 from the test agent using those copies as attachments on 09. `roundtrip.png` and `dashboard-09.png` show the resulting reply. I downloaded the files independently from dashboard history and compared the bytes and SHA-256 against the originals and server digests (`history.json`). This checks both directions rather than relying on the send receipt.

`final-build.log` and `tests.txt` cover the clean transport fix before rebase. The paired run predates the concurrent composer-only Android change `fce1348b`. Rebase retained the same transport and tests in `adf1ae9cff96d65ca1106842f8251695eba3b20d`; `rebased-build.log` covers the merged source. No OTA release was performed. `cleanup.txt` records the port check after stopping the AVD and default adb while leaving 5582 alone.

## Evidence index and limits

- `build.log` and `build.status` record the initial media build. `expired-build.log` and `recovery-build.log` cover the two timing probes. `expired.png` and `recovery.png` show their respective composer outcomes. The timing patch is evidence only and is absent from the app source.
- `review.png`, `command.png`, `decision.png` and `sudo.log` document the first, inconclusive approval attempt. Files with suffix 2 document the successful repeat. `phone-pending-on-emulator.png` shows the third request reaching the shared queue; `phone-receipt.png` shows how it was decided.
- `Durmak5584.*` are generated test inputs. `picker.png` shows Android’s picker. `media.png` and `history-before.json` cover the old controller. `inline.png` shows 07 before adding 08, while `media-final.png` shows both. `history.json` contains the final filtered records; `dashboard-NN.png` shows each numbered rendered article except 05, which failed. The old 03 article has its attachment path obscured. `agent-receive.sha256` compares the two addressed downloads to their inputs.
- Each `.status` is the corresponding Gradle exit code. `final-build.status` covers the pre-rebase APK and `rebased-build.status` covers the final source. `rebased-tests.txt` counts 142 tests from Gradle XML with zero failures, errors or skips. Both `testDebugUnitTest` and `assembleDebug` succeeded. `git ls-remote origin refs/heads/main` returned `adf1ae9cff96d65ca1106842f8251695eba3b20d` after the code push.

The live job conversation was isolated by recipient, not by notification delivery. The 09 reply reached the owner’s phone as a notification. Do not use a live owner mailbox for automated agent replies. Route future fixture replies to a separate test inbox with no owner notification consumer. This run has ended with no retries scheduled. No phone preferences were changed.
