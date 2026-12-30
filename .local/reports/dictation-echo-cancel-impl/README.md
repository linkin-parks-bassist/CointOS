# Desktop dictation echo cancellation

**Raw remains the default.** WebRTC helped with competing speech on a stationary
path but damaged wanted words when the room response changed. In one development
replay it turned “Do not publish the changes until the review is complete” into
“Publish the pages until the review is complete.” The extra startup time also
exceeded 40 ms. This is an experimental setting for desktop dictation only.

## Enable or roll back on halomit

The installed `~/.local/bin/dictated` matches `scripts/dictation/dictated.patch`
applied to its original base. Its existing `dictate.service` drop-in puts this
checkout on `PYTHONPATH`; the venv and models under `~/.local/share/dictate/`
remain unchanged. Restarting interrupts capture, so use `dictate status` to see
when it is idle. To enable:

```sh
d=~/.config/systemd/user/dictate.service.d
mkdir -p "$d"
printf '[Service]\nEnvironment=DICTATE_AEC=1\n' > "$d/echo-cancel.conf"
systemctl --user daemon-reload
systemctl --user restart dictate.service
```

To roll back:

```sh
rm -f ~/.config/systemd/user/dictate.service.d/echo-cancel.conf
systemctl --user daemon-reload
systemctl --user restart dictate.service
```

Only `1` opts in. With `0` or unset, the daemon launches the original recorder
directly. Ten comparisons against the pre-change daemon gave identical Popen
arguments across the five entry modes and both off settings. No changes to
Android, file transcription or global PipeWire configuration are required.

`cointos/dictation_aec.py` resolves default ALSA node serials for each recording.
On this host they corresponded to Samson Q2U and PreSonus AudioBox. A local
`pw-cli -m` owns the WebRTC module. Monitor mode captures the output mix rather
than creating a sink. The virtual mono 48 kHz source uses priority −1000 because
a positive trial priority displaced the fixture microphone. Only `pw-record`
targets `dictate.aec.<pid>`; its 16 kHz s16 output feeds the existing Silero
path. The start cue waits up to 350 ms for PCM without consuming it. The helper
checks links and defaults every half second. Missing tools, unsupported default
buses, disconnection or a route change tear down the graph and exec ordinary
capture. This can introduce a gap. Check `journalctl --user -u dictate.service`
for “WebRTC capture active” or “using raw capture”. Direct playback and effects
routed into the monitored output supply the reference. A separate wireless mix
or an output bypassing that sink does not.

## What was measured

No live near-end speaker was available headlessly. `isolated` starts a private
PipeWire 1.0.5 server and WirePlumber 0.4.17 without hardware monitors. Two
null adapters advertise `device.api=alsa` to exercise the production route
selector. A single stereo `pw-play` supplies synchronized simulated microphone
and far-end signals to separate nodes. The actual WebRTC module receives both
mic channels and both speaker monitor channels. The installed daemon's voice
recorder and a concurrent raw recorder supply paired PCM. No hardware, physical
room, hotkey delivery or live recipient is part of these WER tests.

The scorer aligns whole streams by correlation with mic and clean signals,
respectively, before segmenting at known clip boundaries. It uses installed
`Engine.transcribe_long` (Silero, Parakeet-TDT 0.6B v2 int8), not message
assembly or live partial typing. Word error rate is summed Levenshtein edits
over reference words, tokenized as lowercase ASCII alphanumeric runs. Each log
contains reference, raw and filtered transcripts. `verify.py` checks all counts
with a separate full-matrix implementation. Real-time scheduling and resampling
mean repeats differ, including on raw. These paired fixtures are not independent
estimates of accuracy on David's voice.

## Paired results

| Fixture | Words | Raw edits (WER) | WebRTC edits (WER) |
|---|---:|---:|---:|
| Report corpus, fixed clock | 122 | 37 (30.3%) | 61 (50.0%) |
| Report corpus, 80 ppm mismatch | 122 | 35 (28.7%) | 43 (35.2%) |
| Human, quiet | 308 | 9 (2.9%) | 9 (2.9%) |
| Human, competing speech at 50 ms | 308 | 167 (54.2%) | 130 (42.2%) |
| Human, 24 ms path after far-only speech | 192 | 125 (65.1%) | 70 (36.5%) |

`replay.txt` uses the report's twelve synthetic utterances twice, including
changing room delays and music with or without competing speech. The continuous
filter must readapt each time. The fixed-clock “Do not publish…” became “I'm
not sure if”; “blue” became “view”. The drift version lost “Do not”. Stock
WebRTC (`stock.txt`) gave 37→72 and 40→74 edits, respectively, dropping that
entire instruction twice. Turning off its additional noise suppression gave
40→48 and 33→50 edits in development (`development.txt`), so the implementation
uses `webrtc.noise_suppression=false`. The final replay above retains the
regression instead of selecting the best run. The report's offline FIR scores
are not scores for this WebRTC implementation.

`human.txt` pairs the first twelve utterances in ID order with silence, then
with recordings 12–23 repeated or cropped to fit. Both voices are different
passages by the same reader. The 278.94 s replay uses a 50 ms echo path with
reflections and varying echo gain (0, −6 and +6 dB target speech-to-echo
ratios before padding effects). Stock WebRTC (`human-stock.txt`) yielded 9→9
edits in quiet and 176→158 under competition, each over 308 words. The human
recordings used the same monitor and recorder signal path as the final replay;
the later start-cue wait and active-link check do not process PCM.
In clip 14 the raw words were correct, but filtering changed “similes” to
“similar is” and dropped “and its”.

`steady.txt` uses other LibriSpeech clips, sorted rows 24–59 (zero based), with
a fixed 24 ms path, reflections and noise. Twelve far-only clips trained the
filter before twelve mixed clips. Playback-only insertions fell from **119 to
zero** (no reference words, so WER is undefined). Despite lower mixed WER,
“sweat” disappeared and “The buzzer's whirr triggered his muscles into complete
relaxation” was reduced to “The buzzer”. No sending was tested.

## Timing and regression checks

Packet times are monotonic read completions sampled at matching audio positions
every 100 ms after alignment. Added median/p95 was **24.0/32.0 ms** on the
final synthetic replay and **26.7/26.7 ms** on the 24 ms replay. The 50 ms human trial added **38.6/48.0 ms**. The
development replay reached 61.4 ms p95, above the 40 ms target. These figures
exclude launch and recognition. In `lifecycle.txt`, 20 paired voice starts added
**47.8/50.0 ms** median/p95 from call to first PCM. Three keyboard starts added
about 47 ms each. Other paired voice runs gave 50.1 ms p95 on the original
module and 112.8 ms during overlapping tests. Treat latency as load-dependent.

`lifecycle.py` verified unchanged defaults, normal stop, forced kill, survival
of the request thread's exit, missing module host, output removal during
capture and raw fallback without an output. The daemon patch round-tripped
exactly. `check-agent-keys` and `check-long-hold` passed. `check-controls`
passed its control and focus tests but reproduced the documented repeated
sentence failure (“jumps” → “dumps”, in addition to “dog” → “non”) with
synthetic samples fed directly to the decoder, bypassing AEC. All 14
`tests/cointos/test_voice.py` assertions passed; one exceeded the 0.1 s quick
budget under load, so the timing-relaxed rerun used `COINTOS_QUICK_LIMIT=1`.

## Reproduce on halomit

From this directory with the patched daemon installed:

```sh
py=~/.local/share/dictate/venv/bin/python
./isolated "$py" lifecycle.py
./isolated "$py" replay.py
r=$(mktemp -d)
"$py" -m pip install --target "$r/deps" duckdb==2.0.1
curl -fL https://huggingface.co/datasets/hf-internal-testing/librispeech_asr_dummy/resolve/main/clean/validation-00000-of-00001.parquet -o "$r/speech.parquet"
for run in human steady; do
  PYTHONPATH="$r/deps" ./isolated "$py" "$run.py" "$r/speech.parquet"
done
rm -rf "$r"
python3 verify.py stock.txt development.txt replay.txt steady.txt human.txt human-stock.txt
```

Speech source: Panayotov, Chen, Povey and Khudanpur, [LibriSpeech](https://www.openslr.org/12/)
(CC BY 4.0), Hugging Face dummy validation subset, speaker 1272. `human.py`
checks the exact parquet SHA-256. The scripts mix and filter recordings locally;
only text evidence is committed. To repeat the stock comparison, omit the
`aec.args` line in a disposable checkout. PipeWire's Unix socket requires a short
path, so the isolated runtime uses a private temporary directory under `/tmp`.
