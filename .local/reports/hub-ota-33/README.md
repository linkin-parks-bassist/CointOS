# Android Hub 0.30 (build 33)

Base `origin/main` `b5daa3292ef6eb0b5e5bb9bcb940901fa0137ea8` (`Remove Android Hub sudo result and expiry banners`), verified with `git merge-base --is-ancestor b5daa329 origin/main`. The version bump commit `15720f9fa9dd5cd0a451739059c6d82207f76348` was built and pushed before this record.

## Changes since 0.29 (build 32, 2fa7001b)

- Answered or expired sudo requests disappear without result or expiry banners; decisions no longer show an unconfirmed notice. The poll reads `authenticate` directly and tests cover the removed banners.

The APK does not deploy server code.

## Verification

The OTA script uses `app-debug.apk` because Android updates must match the installed signer. The separate unsigned release variant is not the OTA payload.

- `build.log`, `build.exit`: OpenJDK 21.0.13.1 clean offline build (`./gradlew --offline clean testDebugUnitTest assembleDebug`) succeeded. `tests.txt` aggregates `testDebugUnitTest` XML: 144 passed, 0 failed, 0 errors, 0 skipped.
- `apk.txt`: package `org.cointos.hub` 0.30 (33); installed debug APK is byte-identical to the built `app-debug.apk`. Its V2 signer certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 31's recorded signer (and build 32's installed APK); the build 31 record is `.local/reports/hub-ota-publish/endpoint.txt`.
- `bump.txt`: remote main verified at `15720f9fa9dd5cd0a451739059c6d82207f76348` before evidence publication. `base.txt`: base `b5daa329`. `before.txt`: previous HTTPS manifest (0.29/32).
- `version.json`: `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published 12,129,539 bytes with SHA-256 `7ab99ae1858ce356a0ba565a5fc27db209a8512498d9f561bc73ef55c77b5e01`.
- `endpoint.txt`: `verify.py` fetched the owner HTTPS version (HTTP 200, 138 bytes) and download (HTTP 200, 12,129,539 bytes). The manifest matched the local APK and the download matched byte for byte. This verifies availability, not installation on a phone.
