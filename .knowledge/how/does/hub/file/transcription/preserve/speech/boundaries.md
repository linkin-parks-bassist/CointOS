---
status: green
revised_at: "2026-12-30T14:48:37+00:00"
---

The legacy Hub file endpoint wraps uploaded PCM in a WAV through chat.dictate → telegram_voice.transcribe_audio → dictate.service's file command. Live Hub previews and finals use the same daemon via hub_speech.decode on a growing phrase rather than waiting for release. The daemon patch in scripts/dictation/dictated.patch delegates Engine.transcribe_long to cointos.dictation_file on its checkout PYTHONPATH. This applies to all file callers, including Telegram, not keyboard or agent live capture. Decode up to 25 seconds whole because even padded VAD clipped the first 80 ms of a synthetic “Do not”. Partition longer files without skipping samples by cutting in a low-energy 320 ms interval between 16 and 25 seconds per window. A continuous speaker can still straddle a cut. Narrow spelling corrections precede dictatelib.clean. See .local/reports/voice-accuracy-fix/README.md for the synthetic replay and limitations. [[what/are/the/hub/voice/recording/limits.md]] owns total duration.
