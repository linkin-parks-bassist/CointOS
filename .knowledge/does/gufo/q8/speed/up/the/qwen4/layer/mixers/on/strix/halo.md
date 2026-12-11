---
status: green
revised_at: "2026-12-11T02:52:06+00:00"
---

Yes in the isolated single-token operator test. Eight alternating timing pairs on the Halo compared the 80 native BF16 layer mixers with Gufo’s Q8_0 vector kernels at Qwen4’s actual dimensions. Each operator received one normalized input from a public activation capture. Median time across all 80 modules was 3.741 ms for native BF16 and 2.852 ms for Gufo Q8, a saving of 0.890 ms. Both timings include the down and up projections, nonlinearities, fold and synchronization. Q8 also pays for both activation packs. Common input normalization, data upload and the final vocabulary-side mixer are outside this timer.

The 160 matrices shrink from 676,331,520 to 359,301,120 encoded bytes. Quantizing both weights and activations changed the pooled mixed output by 1.033% in relative L2. A separate CPU replay isolating weight quantization over fifteen original inputs at each of the 80 modules changed the mixed output by 0.533% pooled and 1.243% in the worst module. Cumulative generation quality and full-model speed require an integrated run. The production weights and arithmetic are unchanged.

The earlier, bit-exact BF16 exponent codec shrank 685 MB to 519 MB across all 162 matrices including the output mixer, and slowed the matched 4k decode shim test. The native repository’s top-level README owns those historical results.

Evidence is in `followon/verify-row-cost.kRAGWS/{hc_gufo_probe.hip,hc_gufo_time.py,hc-gufo-time.log,hc_weight_replay.py,hc-weight-replay.json}` under the cutover directory in [[what/is/the/current/qwen4/native/deployment.md]].
