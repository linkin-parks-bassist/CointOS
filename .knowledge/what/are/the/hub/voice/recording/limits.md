---
status: green
revised_at: "2026-12-30T16:01:44+00:00"
---

No 60-second limit. David requires recordings of any practical length, including hands-free capture. HostSpeech writes 16 kHz mono PCM16 to a private temporary file without a timer. While capture continues, paired POST dictate?live=… sends about 300 ms at a time, catching up in blocks of up to a second. The phone owns the byte checkpoint, so a lost reply or expired server stream replays only uncommitted audio. A finished request or 30 seconds of inactivity releases the server worker. The phone removes its temporary audio after capture and transcription or cancellation.

cointos.hub_speech starts hub_vad.py under ~/.local/share/dictate/venv/bin/python with the desktop Silero model. It keeps onset context and waits for 37 quiet 32 ms frames after the detector's 100 ms silence interval. It decodes rolling WAV snapshots through the resident dictate.service file command. A 20-second decode boundary freezes a prefix without sending it. Only a pause or finish returns finals. [[how/does/the/android/hub/composer/work.md]] owns delivery.

Legacy file-only paired POST dictate accepts up to 30 minutes (MAX_DICTATION_BYTES) with a 120 s transcription timeout and a 150 s client read timeout. [[how/does/hub/file/transcription/preserve/speech/boundaries.md]] owns the daemon's long-file policy.
