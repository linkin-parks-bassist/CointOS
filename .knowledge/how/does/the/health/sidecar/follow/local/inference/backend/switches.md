---
status: green
revised_at: "2026-12-04T04:06:10+00:00"
---

`resolve_local_inference_probe` in `cointos/health_sidecar.py` (commit `41fd64b0`) resolves the active local inference health URL, alert target, and D-state process substrings on each probe pass instead of pinning a static Halogen URL.

Precedence:
1. Explicit environment override (`COINTOS_INFERENCE_URL` -> target `local-inference`; `COINTOS_HALOGEN_URL` -> target `halogen`).
2. Live scheduler configuration (`~/.config/cointos-scheduler/<profile>.json`, using `default_local_backend` from `~/.config/cointos/<profile>.json` or `default_backend` when `location == "local"`, falling back to `backends["local"]`). Trailing `/v1` is normalized to `/health`. Step-mode / `cointos_scheduler.control_socket` / Halogen-named backends target `halogen` (`flash_serve`, attaching Halogen `/control` info); other local OpenAI-compatible servers such as `llama-server` target `local-inference` (`llama-server`/`flash_serve`, skipping `/control`).
3. Static `DEFAULT_HALOGEN_URL` fallback when scheduler configuration is absent.

Switching between `halogen` and `local-inference` clears retired `_unresponsive_since` and `_wedged_since` timers so stale outage state does not carry over. Both `halogen` and `local-inference` are in `CORE_SERVICE_TARGETS`, and `read_halogen_kfd_snapshot` captures both `flash_serve` and `llama-server` engine processes. Clean systemd stops never suppress outages for either target.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m unittest tests.cointos.test_health_sidecar.HealthSidecarTests.test_local_inference_probe_follows_scheduler_backend_switch tests.cointos.test_halogen_kfd_evidence.HalogenKfdEvidenceTests.test_kfd_snapshot_captures_llama_server_engine_process -q
```
