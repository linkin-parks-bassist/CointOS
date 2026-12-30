# Keep PC playback out of dictation

**First try PipeWire WebRTC echo cancellation for desktop dictation.** Route only
the dictation recorder to its virtual source. **That cannot clean the Android
mic.** For Hub in the same room, the playback PC needs to capture its speaker
reference *during* the phone recording, then align it to the uploaded PCM before
speech detection. Capturing at upload time is too late. The prototype supports
testing that approach, not enabling it by default: it removed most competing
speech errors but sometimes damaged words over instrumental music.

## Two different signal paths

* Desktop: `dictate.service` runs `~/.local/bin/dictated`. Its `recorder()`
  starts `pw-record` on the default input (Communication role, node `dictate`,
  16 kHz mono s16). Agent voice additionally requests 5 ms latency and unbuffered
  stdout. Silero consumes 512-sample frames before Parakeet-TDT 0.6B v2 int8
  decoding on CPU. Keyboard partials can already be typed before finalization;
  agent voice displays drafts and delivers finals to the selected recipient.
  Therefore clean the signal **before** VAD, not the text afterwards. See
  `scripts/dictation/dictated.patch`, `cointos/voice_focus.py` and
  `~/.local/share/dictate/lib/dictatelib.py`. The installed Kokoro assets in
  `~/.local/share/kokoro-tts/` are synthesis, not the recognizer.
* Phone: under `android/app/src/main/java/org/cointos/hub/`, `Dictation.kt`
  owns press, lock, finish and cancellation. `HostSpeech.kt` opens Android
  `AudioRecord(MIC)` at 16 kHz mono PCM16, polling nonblocking reads every
  20 ms into a cache file. **Only after finish** does `Channel.kt` stream the
  file as `audio/pcm` via the `dictate` route inside POST `/dashboard/chat/paired`
  (150 s read timeout). There is no live server start signal. Cancellation
  suppresses sending; the file is deleted in `finally`.
* `cointos/service.py` → `cointos/hub_channel.py` → paired `_chat` →
  `cointos/chat.py:dictate` writes decrypted chunks to a temporary mono WAV,
  rejecting empty, odd-length or over-57,600,000-byte PCM (30 min).
  `cointos/telegram_voice.py:transcribe_audio` issues a local `file` request
  over `$XDG_RUNTIME_DIR/dictate/ctl.sock` with timeout 120 s. This is not a
  guaranteed total deadline: conversion and retry can follow an exception.
  `dictated` reads the WAV, runs `Engine.transcribe_long` (Silero with 0.5 s
  silence and 200 ms padding, then Parakeet) and cleans text. The server removes
  the temp directory. Hub sends nonblank text via the composer; errors leave
  the draft unsent. This path never opens the desktop microphone.

## Desktop: (a) supplies the filter; (c) selects its output

Read-only halomit inspection (`wpctl status -n`, `pw-link -l`, `pactl list short
sources`, `ldd`) found PipeWire 1.0.5, WirePlumber 0.4.17, the native
`libpipewire-module-echo-cancel.so` and `spa-0.2/aec/libspa-aec-webrtc.so`
linked to `libwebrtc_audio_processing.so.1`. No AEC source appeared. Defaults
were Samson Q2U input and PreSonus AudioBox output. EasyEffects output and
direct clients feed PreSonus, whose monitor has FL/FR at 48 kHz. In contrast,
`speaker_sync` feeds `Wireless-Speakers-Capture` through its own monitor.
Verify the audible path for each trial: the default alone cannot identify it.

Proposed module arguments for an isolated trial, **not installed**:

```ini
name = libpipewire-module-echo-cancel
args = {
    library.name = aec/libspa-aec-webrtc
    monitor.mode = true
    audio.rate = 48000
    audio.channels = 1
    audio.position = [ MONO ]
    capture.props = { target.object = "alsa_input.usb-Samson_Technologies_Samson_Q2U_Microphone-00.iec958-stereo" }
    sink.props = { target.object = "alsa_output.usb-PreSonus_Audio_AudioBox_USB-01.iec958-stereo" }
    source.props = { node.name = "dictate.aec" }
}
```

In [the 1.0.5 module](https://github.com/PipeWire/pipewire/blob/1.0.5/src/modules/module-echo-cancel.c),
monitor mode makes `sink.props` a capture stream on the sink, avoiding a
new default playback sink. WirePlumber links it; verify monitor ports and
downmix rather than assuming the links. Resolve the current physical nodes
at session start instead of hardcoding USB suffixes. For wireless playback
use `speaker_sync` only if it carries that mix; test transport delay separately.
If monitor routing fails, trial the normal AEC sink → real output topology
with the player explicitly routed into that sink. Bypassing clients then
escape cancellation. Avoid feedback through EasyEffects or the AEC source.

Use `pw-record --target dictate.aec` with existing recorder flags when opted
in. Keep GNOME defaults intact; stop the trial graph after use. Routing alone
does no subtraction. On missing nodes or reroute, signal degraded mode and
return to ordinary capture. Budget roughly 10 ms AEC blocks plus graph and
resampling buffers; target ≤40 ms added p95 input latency, measured against
raw, before the existing 32 ms VAD frames and ~300 ms partial cadence.
No live graph changes, listening tests or latency measurements were made.

## Phone: (b) needs a synchronized playback reference

Android platform AEC normally references the **phone's** render path. It does
not know what PreSonus played. Likewise, the PC AEC source contains Q2U
samples, not Android samples. A live alternative would need to stream phone
PCM into a clock-aligned PC graph or send the PC mix to the phone. Neither is
necessary for the existing finish-then-transcribe UX.

For an opt-in same-room trial, extend the existing Hub recording lifecycle:

1. On press, start the mic immediately while sending a paired start request
   bound to this server, recording ID and paired client. Capture only that
   session's actual output monitor into bounded RAM with sample counters and
   monotonic timestamps. Keep stereo for distinct speaker paths (16 kHz s16
   stereo costs 115.2 MB for 30 min). No continuous desktop recording. Use
   request timing to bound the start offset, not as sample synchronization.
   Leave any unmatched leading phone audio intact.
2. On finish, stop reference capture promptly and pair it with the upload.
   Cancel, disconnect expiry, timeout and server changes must release buffers;
   cap concurrent sessions and never log or return playback audio. If another
   host is playing, or sound is from an unrelated source, use raw PCM.
3. Before `transcribe_audio`, estimate delay in overlapping windows, fit lag
   slope to compensate clock drift by resampling, then estimate a regularized
   filter per speaker. Crossfade window boundaries and freeze adaptation
   during dominant near speech. Bypass uncertain matches, clipping, insufficient
   overlap or route changes. Keep the raw WAV available for fallback. Target
   ≤250 ms extra p95 after upload for 30 s clips; process long recordings in
   bounded blocks with a 5 s preprocessing cap and preserve ASR time. Test
   the 150 s read timeout separately. These are design targets, not guarantees.

## Reproducible offline experiment

From the repository root:

```sh
~/.local/share/dictate/venv/bin/python .local/reports/dictation_echo.py
```

`dictation_echo.py` runs the installed `Engine` in-process without starting
the daemon, accessing devices or emitting messages. Dependencies here:
eSpeak NG 1.51, SciPy 1.18.1, NumPy and sherpa-onnx 1.13.8 with the installed
dictate models. It calls `transcribe_long` on PCM16-round-tripped arrays,
not the socket, replacement rules or streaming desktop decoder.

Twelve written English prompts (122 words, 52.06 s) rotate three synthetic
voices and four speeds. Seeded original plucked chords, bass pulses and noise
hats play alone on six clips or with a competing synthetic **spoken**, not
sung, line on six. Each group covers whole-clip speech/echo ratios −6, 0,
+6 dB twice. A short low-pass, direct arrival delayed 25–277 ms in this run,
four early reflections and a 300 ms decaying random tail model a stationary
room. Near speech has added noise (~34 dB SNR). Repeat the same clips with
80 ppm playback clock mismatch. These are paired development fixtures, not
independent validation, measured room responses or real songs.

`cancel(mic, ref)` searches ±500 ms by first-difference cross-correlation,
bypassing weak peaks (<0.08 normalized magnitude). It fits a 1,600-tap
ridge FIR with 4 ms pre-arrival allowance using Toeplitz normal equations,
then subtracts predicted echo. A scalar delay and gain would miss reflections.
This is a single mono, whole-clip fit, not the drift-tracking design above.
Clean speech and true delay are scoring inputs only. The final run uses fixed
gain across conditions after an exploratory peak-scaled run changed clean
scores with mixture level. No prompts were discarded.

| Playback / clock | Reference words | Clean edits | Raw edits | Filtered edits | Mean gain |
|---|---:|---:|---:|---:|---:|
| Instruments / fixed | 61 | 0 | 4 | 4 | 16.1 dB |
| With speech / fixed | 61 | 0 | 32 | 0 | 15.3 dB |
| Instruments / 80 ppm | 61 | 0 | 2 | 4 | 5.7 dB |
| With speech / 80 ppm | 61 | 0 | 24 | 2 | 7.4 dB |

WER is summed word Levenshtein edits divided by written words after lowercase
ASCII alphanumeric tokenization. **Fixed: 36/122 (29.5%) → 4/122 (3.3%).
Drift: 26/122 (21.3%) → 6/122 (4.9%).** Mean gain averages per-clip
`20 log10(RMS(raw−clean)/RMS(filtered−clean))`, including bypasses; it
penalizes speech damage. Fixed delays matched 12/12; drift bypassed three
instrumental clips. Filtering took 113 ms total fixed and 108 ms with drift,
excluding ASR. Silent and unrelated white-noise references bypassed in all
checks. With no near talker, fixed playback produced 69 raw words across the
six competing-speech clips versus zero filtered; instruments produced zero
either way. This does not prove reliable suppression of lyrics. Instrumental
WER worsened with drift despite signal improvement, so don't gate on dB alone.

## Rollout gates

1. **Desktop first:** in an isolated graph verify Q2U → AEC → recorder and
   actual monitor → AEC, including EasyEffects, direct and wireless cases.
   Use consenting speakers and original playback. Compare concurrent raw
   and processed capture offline before testing hold, toggle, stop and focus
   routing with fixture recipients. Check p95 latency, first words, dropouts,
   device changes and unchanged default routing after teardown.
2. **Phone shadow trial:** implement paired reference lifetime and alignment
   without changing what gets sent. Test both lag signs, late starts, moving
   phone, stereo imbalance, Bluetooth buffering, ±100 ppm drift, packet
   stalls, simultaneous sessions, cancellation and a full 30-minute upload.
   Verify raw fallback, no cross-session reuse and cleanup on every exit.
3. **Enable per route only after fresh paired tests:** for each device use
   ≥100 unseen utterances per condition (quiet, instruments, vocal playback)
   over multiple positions and volumes. Blind-score raw versus candidate
   against human transcripts. Require ≥30% relative vocal-playback WER
   reduction, ≤1 percentage point regression in either other group, no
   playback-only sends in 100 trials, no lost negations introduced, and the
   latency budgets above. Report counts and paired uncertainty; expand
   inconclusive samples. Keep an immediate raw-mode switch.
