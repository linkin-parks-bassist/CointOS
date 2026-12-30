# Android Hub 0.31 (build 34)

Base `origin/main` `ff64b3e9d93c82abed51c6911726bead4f86427f` (`Match Telegram's composer IME flags and remove IME double-space periods`), verified with `git merge-base --is-ancestor ff64b3e9d93c82abed51c6911726bead4f86427f origin/main`. Build 33 base was `d2775bf03bf44d47e622710e3eabad8f16440ab3`; the only source commit between build 33 and this build is `ff64b3e9`. The version bump commit `f90214754e14e38d969da32e745ce568576d0f16` was built from the dedicated worktree branched at `ff64b3e9` and pushed before this record.

## Changes since 0.30 (build 33, d2775bf0)

- The compose field now reports Telegram's composer input type `0x24001` (`TYPE_CLASS_TEXT | TYPE_TEXT_FLAG_CAP_SENTENCES | TYPE_TEXT_FLAG_MULTI_LINE`, no app-supplied `AUTO_CORRECT` bit) and IME options `0x50000006` (`IME_FLAG_NO_ENTER_ACTION | IME_FLAG_NO_EXTRACT_UI | IME_ACTION_DONE`) to the keyboard.
- The IME double-space period behavior is removed: when the IME deletes a single trailing space and commits `". "` or `".\u00A0"`, the interceptor restores a single space.

The APK does not deploy server code.

## Verification

The OTA script uses `app-debug.apk` because Android updates must match the installed signer. The separate unsigned release variant is not the OTA payload.

- `build.log`, `build.exit`: OpenJDK 21.0.13.1 clean offline build (`./gradlew --offline clean testDebugUnitTest assembleDebug`) in the dedicated worktree at the bump commit succeeded. `tests.txt` aggregates `testDebugUnitTest` XML: 146 passed, 0 failed, 0 errors, 0 skipped. `composer.txt` records the `Conversation.kt` grep at `ff64b3e9` and the derived constants `COMPOSER_INPUT_TYPE = 0x24001` and `COMPOSER_IME_OPTIONS = 0x50000006`.
- `apk.txt`: package `org.cointos.hub` 0.31 (34); installed debug APK is byte-identical to the built `app-debug.apk`. Its V2 signer certificate SHA-256 `5eb7556624fb668fedb09d5fe84118ccc07ee76cf7e991f3d04f5eefb7ba4f91` matches build 31's recorded signer and builds 32 and 33.
- `bump.txt`: remote main verified at `f90214754e14e38d969da32e745ce568576d0f16` before evidence publication. `base.txt`: base `ff64b3e9`. `before.txt`: previous HTTPS manifest (0.30/33).
- `version.json`: `bash scripts/publish-hub-apk.sh "$HOME/.local/state/cointos/cointel"` published 12,129,539 bytes with SHA-256 `e2c1474d7782fa53396cdd38002f55d8fe2ac1b77188bcc176be9c44e394c740`.
- `endpoint.txt`: `verify.py` fetched the owner HTTPS version (HTTP 200, 138 bytes) and download (HTTP 200, 12,129,539 bytes). The manifest matched the local APK and the download matched byte for byte. This verifies availability, not installation on a phone.
