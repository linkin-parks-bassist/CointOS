# Android Hub 0.29 (build 32)

The requested base `2f4c4192` advanced to `c8d250a2` on origin/main during the build. The intervening commit changed only the sudo routing report, so the Android sources and publisher were identical. See `base.txt` and `android-changes.txt`.

## Changes since 0.28 (build 31, e09a2e45)

- Replies now show a full-width sender strip attached to the typing surface, with cached image thumbnails. The strip follows the swipe and springs back on release.
- Section changes follow finger movement and settle faster. Tapping a message no longer opens the dialog or selects text.
- Chat displays verified images inline and associates granted files with their chat events.
- Background inbox jobs request earlier checks. On Android 12+, an idle alarm requests expedited networking when normal jobs stall.
- The reconnect banner waits three seconds to avoid flashing during brief outages. If a message POST handshake is rejected, Hub retries once with the same submission ID.

Related server changes in this range include dashboard image previews and off-page reply thumbnails (`06f7b8de`), plus Hub sudo reviews and addressed reply routing (`2f4c4192`). The APK does not deploy server code.

## Verification

The OTA script uses `app-debug.apk` because Android updates must match the installed signer. The separate unsigned release variant is not the OTA payload.

- `bump.txt`: remote main verified at `2fa7001b636dce3ca3861e19cf031a33096c1e27` before publication.
- `build.log`, `build.exit`, `release.txt`: OpenJDK 21 clean build, lint and both APK variants succeeded. `tests.txt` aggregates the testDebugUnitTest XML before publication: 142 passed, 0 failed, 0 errors, 0 skipped.
- `apk.txt`: package `org.cointos.hub` 0.29 (32) has the same signing certificate as build 31. `before.txt` records the previous HTTPS manifest.
- `version.json`: `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published 12,129,539 bytes with SHA-256 `87ba5a66392897667062d62a5e2fc19b0d94c76821136d893f9701e011c06304`.
- `endpoint.txt`: `verify.py` fetched the owner HTTPS version (HTTP 200, 138 bytes) and download (HTTP 200, 12,129,539 bytes). The manifest matched the local APK and the download matched byte for byte. This verifies availability, not installation on a phone.
