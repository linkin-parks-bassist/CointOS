---
status: green
revised_at: "2026-12-05T06:38:24+00:00"
---

`resolve_local_inference_probe` in `cointos/health_sidecar.py` resolves the active local inference health URL, alert target, and process names on each probe pass instead of pinning a static Halogen URL.

Precedence:
1. Explicit environment override (`COINTOS_INFERENCE_URL` selects `local-inference`; `COINTOS_HALOGEN_URL` selects `halogen`).
2. Live scheduler configuration (`~/.config/cointos-scheduler/<profile>.json`, selecting `default_local_backend` from `~/.config/cointos/<profile>.json` or `default_backend` when `location == "local"`, falling back to `backends["local"]`). Trailing `/v1` is normalized to `/health`. Step-mode, `cointos_scheduler.control_socket`, or Halogen-named backends target `halogen` (`flash_serve`, attaching Halogen `/control` info), while other local OpenAI-compatible servers such as `llama-server` target `local-inference` (`llama-server` and `flash_serve`, skipping `/control`).
3. Static `DEFAULT_HALOGEN_URL` fallback when scheduler configuration is absent.

Switching between `halogen` and `local-inference` clears retired `_unresponsive_since` and `_wedged_since` timers so stale outage state does not carry over. Both `halogen` and `local-inference` remain in `CORE_SERVICE_TARGETS`, and `read_halogen_kfd_snapshot` captures both `flash_serve` and `llama-server` engine processes. Both inference targets map to the `inference` approval target. A clean stop alone leaves alerts enabled.

`check_kv_misses_now` also resolves the active engine process names and reads their newest start time from `/proc` via `find_process_started_at` (matching exact `argv[0]` basename or `comm`). When `check_kv_cache_misses` sees a candidate miss whose previous turn completed before `engine_started_at <= recorded_at`, it skips that first post-restart cold prefill because volatile KV state cannot survive an engine restart or backend switch. Genuine misses before a later restart and misses on subsequent post-restart turns remain fully alerted.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m unittest tests.cointos.test_health_sidecar.HealthSidecarTests.test_local_inference_probe_follows_scheduler_backend_switch tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_skips_first_turn_after_engine_restart_only tests.cointos.test_health_sidecar.HealthSidecarTests.test_find_process_started_at_matches_exact_engine_binary tests.cointos.test_health_sidecar.HealthSidecarTests.test_check_kv_misses_now_passes_engine_started_at tests.cointos.test_halogen_kfd_evidence.HalogenKfdEvidenceTests.test_kfd_snapshot_captures_llama_server_engine_process -q
```
