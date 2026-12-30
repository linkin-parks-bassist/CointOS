---
status: green
revised_at: "2026-12-30T14:32:21+00:00"
---

No 60-second limit — David's standing requirement (2026-12-29: "I never wanted a 60 second limit anywhere... anywhere it persists it must be extinguished"). Recordings of any practical length must work. The Hub app records to disk without a duration cap, including during hands-free recording. The dictate endpoint streams PCM to disk with only a generous sanity ceiling (30 min, `MAX_DICTATION_BYTES` in cointos/chat.py) and transcription gets a fixed 120 s timeout regardless of clip length (was a 60 s cap + 10 s timeout). Measured 2026-12-29 through the paired Hub production path: a 9m48s clip transcribed in ~21 s (real-time factor ~0.035 under host contention), so a full 30-minute clip projects to ~63 s, inside the 120 s timeout with ~1.9x headroom. Never reintroduce short-duration caps on voice in the Hub or its controller.
