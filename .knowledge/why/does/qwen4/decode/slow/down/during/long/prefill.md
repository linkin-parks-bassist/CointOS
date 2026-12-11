---
status: green
revised_at: "2026-12-11T00:20:35+00:00"
---

Qwen4 decode can slow for two separate reasons: attention work grows with the retained context, and another request's prefill can consume the shared GPU while decode waits. Compare actual populated depth, speculation and scheduling before attributing a rate difference to configured capacity.

In native source `1096de2`, `Engine::append` computes `n_kv=((next+256)/256)*256`, pool count from `next+1`, and splits from that populated extent (`native/engine.cpp:2014–2016`). The serial QSA kernel loops over that extent for each head (`native/qsa.hip`, `attend_tile`), computes K dots before applying the mask, and reads/accumulates V even for zero-weight rows. Its top-512-pool selection therefore does not make the attention scan sparse: at most 2048 selected pool cells plus three tail cells may be live while the scan still covers a 34k populated context. Index scoring and selection also scale with pool count. These source facts identify avoidable work but do not measure its share of elapsed time.

The context audit `f2a38d3` falsifies scanning the entire allocated 262144 capacity per decode token, a four-lane partition defect, and resident prompt duplication. Its CPU geometry sweep verifies runtime pool/split needs fit allocated scratch across accepted capacities. There is a separate fixed capacity cost: request-mode reset clears the complete 6,777,044,992-byte trunk state arena at context262144 (`engine.cpp:701,712`; `context_plan.h`). Resident select/prefill/think do not reset that arena each quantum. This fixed reset cost does not explain per-token decode slowdown.

The withdrawn native deployment used serial trunk sampling, with MTP off. In one real 34k window it decoded about 15.9 tokens/s without competing prefill; concurrent prefill produced lower wall rates. The restored single-lane Vulkan server uses the previous ngram/draft-MTP settings; a completed 40728-token prompt measured 636.72 prefill tokens/s and 1700 output tokens at 49.28 tokens/s. These are different configurations and workloads, not a matched causal decomposition. [[what/is/the/current/qwen4/native/deployment.md]] owns active configuration and qualification limits.

The earlier four-slot request-mode server also demonstrated contention: an approximately 80k cold prefill reduced other slots' short decode requests to 0.54–0.84 tokens/s despite a 65.09-token/s isolated short smoke. `--parallel1` serializes those request slots, so short requests queue rather than decode beside long prefill; it does not provide prefill preemption or low time to first token. CointOS safe-step preemption applies to compatible step backends. Four configured aliases pointing at one engine are not four execution lanes.
