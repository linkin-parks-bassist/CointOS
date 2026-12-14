---
status: green
revised_at: "2026-12-14T07:49:55+00:00"
---

Use a fresh local CointOS ephemeral with no parent knowledge or event history. Have it answer each follow-up via wait_for_events(parent_message=...), ending with complete_job. Restrict scheduler observations to its instance. Compare per-request metrics by $.instance, including first_output_seconds, native_prefill_seconds, native_prefill_tokens, cached_tokens and native_decode_seconds. Count actual reasoning delta characters separately when the usage receipt reports zero reasoning tokens. Inspect only that probe's token boundaries before native state disappears. Avoid attributing the entire first-output interval to GPU work.

A Qwen4-35B-A3B-Q4_K_M low-effort probe (Chubor, event_b61b4b96d42c2e616b654548fb0cc894) had 18,157 setup tokens and a 78-token task. The two setup segments shared at least 1,694 matching tokens across three large blocks. Cold native prefill took 40.96 seconds for 18,232 tokens. Tool discovery added a separate step. Six later messages needed 251–285 fresh tokens apiece, with 0.69–1.33 seconds of native prefill and first-output times of 49.35, 10.98, 8.79, 2.04, 1.54 and 1.53 seconds. Combined native decode was 68.6 tokens/s for 1,256 tokens. All seven short tasks passed, including three supplied and three independent Python checks. This sample establishes neither general accuracy nor the cause of the slow first steps.

To isolate the delay, time admission, backend lock, prompt rendering, resident selection, restore, prefill and checkpoint individually in cointos_scheduler/service.py and control_socket.py. [[how/does/the/dashboard/smooth/live/decode/throughput/in/the/page.md]] explains why a flat chart cannot establish ongoing work.
