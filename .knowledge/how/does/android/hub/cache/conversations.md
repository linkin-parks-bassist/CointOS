---
status: green
revised_at: "2026-12-28T07:16:43+00:00"
---

Android Hub retains the current origin’s roster (256 KiB JSON budget) and up to 50 complete messages per thread (64 KiB each across eight threads), including attachment metadata, in private, backup-disabled conversations-v1 SharedPreferences. Switching origins clears the cache. The roster and selected thread paint before network refresh. Only a resumed chat advances seen state. Drafts remain in memory. See ConversationCache.kt, Hub.kt and CacheTest.kt.
