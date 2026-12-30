# Hub file transcription on halomit

Silero selected samples **1280:62626** of a 62,626-sample recording even after the old 200 ms padding. Losing those first 80 ms changed “Do not send” into “not send”. The same warm CPU Parakeet-TDT v2 0.6B INT8 model recognizes “Do” with the full signal. See `diagnose.log` for the isolated comparison before normal cleanup.

The daemon patch now routes file recognition to `cointos/dictation_file.py`. It decodes recordings up to 25 s intact. Longer recordings are partitioned without gaps or overlap at the lowest mean-power 320 ms interval between 16 and 25 s per chunk. This bounds decoder input without limiting recording duration. Distinctive split spellings of CointOS and context-qualified variants of sherpa ONNX and ONNX are normalized before the usual `dictatelib.clean`. The change covers all daemon file users (including Telegram), not desktop live endpointing. No Android, streaming, transport or send change.

## Replay results

Each row counts a recording once for accuracy. Errors are word-level Levenshtein edits on lowercase `[a-z0-9]+` tokens; accuracy is 100 × (1 − total edits / reference words). Handler p50 includes all three serial passes, including first calls. SHA-256, references, hypotheses and timings for every call are in `before.jsonl` and `after.jsonl`. `score.py` verifies identical PCM and consistent outputs across trials. No external speech or handset was involved.

| Group | Edits before → after | Accuracy before → after | p50 ms before → after |
|---|---:|---:|---:|
| Original 4 | 5 → 0 / 47 | 89.36 → 100% | 196 → 160 |
| Added 24 | 7 → 4 / 219 | 96.80 → 98.17% | 145 → 123 |
| Original joined, 18.93 s | 5 → 3 / 47 | 89.36 → 93.62% | 610 → 544 |
| Added joined, 88.93 s | 9 → 4 / 219 | 95.89 → 98.17% | 3126 → 2333 |
| Silence / low noise, 2 s each | 0 → 0 / 0 | both blank | 26 → 124 / 18 → 108 |
| **All 32** | **26 → 11 / 532** | **95.11 → 97.93%** | **151 → 129** |

The joined clips reuse every sentence, so the independent 28 single waveforms alone scored **95.49 → 98.50%** (12 → 4 edits / 266). First-token mismatches across speech recordings fell from 3 to 1. Both “Check” in the original join and “Do not turn off” inside the long join returned. Across 26 speech clips ≤5 s, p50/p95 was **149/205 → 126/172 ms**. See `score.log` for each original clip. These are host `chat.dictate` calls through the resident socket, including temporary WAV I/O but excluding HTTP. Host load varied between passes; the earlier investigation's 131–171 ms medians were not the baseline for this run. Non-speech takes longer because the model now sees it.

This is a development regression set, not a held-out estimate. The original generator is from `7c6030ac`; added eSpeak NG probes vary voice, rate, leading silence, softened onsets and noise. The spelling rules use observed errors, including “onks runtime”. With only the new boundaries and original cleanup, the same PCM had **23/532** edits (`ablate.log`), so most of the aggregate gain comes from vocabulary normalization. Both ordinary coin controls stayed literal. Other contexts can still trigger false corrections.

Remaining errors include “So hold on”, “10 set” for headset, “Strips Halo”, and “Coin CoS on Trix Halo”. In the long join, “Whisper on Strix Halo” regressed to “Wiscons”. Uninterrupted speech may cross a cut, and passing all samples does not guarantee all words. Two blank controls cannot establish rejection of arbitrary background noise. No real microphone accuracy claim.

## Reproduction and deployment

From the checkout on halomit, run the replay before and after changing the idle daemon. It calls no message endpoint. Keep recording paths out of shared logs unless they are synthetic.

```sh
r=.local/reports/voice-accuracy-fix
PYTHONPATH=. .venv/bin/python "$r/replay.py" > "$r/after.jsonl"
PYTHONPATH=. .venv/bin/python "$r/score.py"
PYTHONPATH=.:$HOME/.local/lib/python3.12/site-packages .venv/bin/python -m pytest -m '' -v tests/cointos/{test_dictation_file,test_voice,test_telegram_voice,test_hub_channel,test_chat}.py
```

For isolated runs, generate raw files with `PYTHONPATH=.:$r .venv/bin/python -c 'import replay,sys; [replay.Path(sys.argv[1],n+".pcm").write_bytes(x) for n,_,x in replay.clips()]' "$dir"` in an empty directory. Run `diagnose.py ~/.local/bin/dictated "$dir"` or `ablate.py "$dir"` under `~/.local/share/dictate/venv/bin/python` with `PYTHONPATH=.`. The diagnostic log predates the final ONNX runtime spelling rule.

`tests.log`: 43 passed plus one subtest, including the paired channel and slow cases. The daemon venv alone lacked aiohttp (`initial-venv-error.log`), so the controller venv used the host numpy path. The quick-only run passed assertions but failed its 100 ms budget (`quick-budget.log`); the multi-minute numpy case is marked slow. The additional live-toggle fixture `scripts/dictation/check-controls` fails identically at line 335 against both original and deployed daemon files (`controls-before.log`, `controls.log`): all 117 words arrived, but “jumps” became “dumps” once in addition to the expected dog/non substitutions. That live path does not call `transcribe_long`. The baseline check substituted only the saved daemon path in the harness.

For deployment the prior patch was reversed on a temporary copy of `~/.local/bin/dictated` (`da88441b2299a43128d15cb6f53e90306dea5d815791331c2247957f80c31252`), then the updated patch applied and byte-compared to the candidate. The checkout received only the changed files. With recording idle, the patched daemon (`38b7ae866a19488be4c805d052159e49d8cc332a00b667bbf744cb2b20d5cd5a`) was installed via copy and `cointos restart dictate.service` reloaded just that unit. The after replay used this live daemon. The CLI only tracks maintenance targets for the controller, scheduler and inference units; none needed restarting.
