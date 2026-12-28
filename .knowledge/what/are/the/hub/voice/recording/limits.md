---
status: green
revised_at: "2026-12-28T17:59:19+00:00"
---

No 60-second limit — David's standing requirement (2026-12-29: "I never wanted a 60 second limit anywhere... anywhere it persists it must be extinguished"). Recordings of any practical length must work. The Hub app records to disk until release with no duration cap. The dictate endpoint streams PCM to disk with only a generous sanity ceiling (30 min, `MAX_DICTATION_BYTES` in cointos/chat.py) and transcription gets a fixed 120 s timeout regardless of clip length (was a 60 s cap + 10 s timeout). Never reintroduce short-duration caps on voice in the Hub or its controller.
