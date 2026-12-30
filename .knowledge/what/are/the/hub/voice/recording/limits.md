---
status: green
revised_at: "2026-12-30T19:02:48+00:00"
---

No 60-second limit. David requires recordings of any practical length, including hands-free capture. HostSpeech writes 16 kHz mono PCM16 to a private temporary file without a timer. While capture continues, paired POST dictate?live=… sends about 300 ms at a time, catching up in blocks of up to a second. Live and file dictation use a 150 s client read timeout. The phone removes its temporary audio after capture and transcription or cancellation.

The phone advances received audio separately from its committed checkpoint. After an uncertain response (including HTTP 409) it retries the frozen stream UUID, offset, flags and bytes with a fresh paired handshake. The server serializes retries and caches eight recent per-offset replies including finals and finish for the single outstanding sender. A finished request releases the VAD worker; 30 seconds of inactivity expires the stream and receipts. Only HTTP 410 (stream gone) starts a new UUID at the committed checkpoint. Replay carries a byte count so the server skips intermediate previews but runs VAD and boundary decodes.

cointos.hub_speech starts hub_vad.py under ~/.local/share/dictate/venv/bin/python with the desktop Silero model. It keeps onset context and waits for 37 quiet 32 ms frames after the detector's 100 ms silence interval. One asynchronous consumer decodes rolling WAV snapshots through resident Parakeet, preserving required boundaries ahead of a replaceable pending preview. A 20-second split freezes a prefix without publishing. Subsequent chunk receipts deliver completed pause finals; finish waits for outstanding boundaries. [[how/does/the/android/hub/composer/work.md]] owns delivery.

Correlate Android HubSpeech hello/POST timings, retry reasons and replay bytes with controller hub_speech VAD/decode timings by UUID prefix and byte offset. Neither log contains dictation content. From the repository root run `PYTHONPATH=. .venv/bin/python scripts/check-hub-speech-retry.py` for a synthetic 63-second comparison with 5a482478.

Legacy file-only paired POST dictate accepts up to 30 minutes (MAX_DICTATION_BYTES) with a 120 s transcription timeout. [[how/does/hub/file/transcription/preserve/speech/boundaries.md]] owns the daemon's long-file policy.
