---
status: green
revised_at: "2026-12-30T10:46:44+00:00"
---

Android Hub retains the current origin’s roster (256 KiB JSON budget) and up to 50 complete messages per thread (64 KiB each across eight threads), including file digests and quoted-image metadata, in private, backup-disabled conversations-v1 SharedPreferences. Switching origins clears the cache. The roster and selected thread paint before network refresh. Only a resumed chat advances seen state. Drafts remain in memory. See ConversationCache.kt, Hub.kt and CacheTest.kt.

The viewer keeps originals in the app cache by server origin and random upload ID. It verifies size and SHA-256 before reuse, using a local digest for legacy responses. A sweep during access removes originals unused for seven days. Sampled previews stay in a bounded in-memory cache keyed by server, event, file and requested dimension. See [[how/to/send/files/to/hub/chat.md]].
