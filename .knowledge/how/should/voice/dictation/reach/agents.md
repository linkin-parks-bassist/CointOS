---
status: green
revised_at: "2026-12-17T21:46:39+00:00"
---

The planned focus-sensitive hotkey should connect the existing incremental dictation daemon ([[global:how/to/dictate/with/speech/to/text.md]]) to native CointOS stream subscriptions. The focused agent subscribes to receive words or short batches and unsubscribes to stop receiving them. Publish speech directly without a voice-start event. The publisher need not address an agent.

Interactive sessions already register as ephemera in `cointos/external_sessions.py`. The remaining routing question is how to identify the exact session when several tabs or threads share a window. Verify that mapping before enabling delivery. Capturing focus once per recording is a proposal. The hotkey binding and behavior on focus changes remain open.
