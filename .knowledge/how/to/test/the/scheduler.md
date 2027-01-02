---
status: green
revised_at: "2027-01-02T10:07:08+00:00"
---

Run `scripts/test` for the quick suite and `scripts/test-slow` for the slow suite. Extra pytest arguments pass through, for example `scripts/test tests/cointos/test_priorities.py`. `pyproject.toml` sets pytest's default to `-m 'not slow'`, and `.venv/bin/python -m pytest -m '' tests` runs everything.

The quick suite uses only synthetic, instant model simulations: in-process generated HTTP providers, temporary SQLite roots, generated workspaces and Unix-control fixtures. It never launches real OpenCode, never touches the GPU and never contacts live services. `tests/conftest.py` fails a quick run if any quick test takes longer than `COINTOS_QUICK_LIMIT` seconds (default 0.1) and lists those tests. The fix is to make the test synthetic or mark it `@pytest.mark.slow` deliberately.

The quick runner caps automatic xdist parallelism at six workers to limit contention for loopback providers and SQLite. Use the suite’s temporary directory so test databases land on tmpfs where available. Event-heavy modules opt into `event_connections` in `tests/cointos/conftest.py` to reuse idle handles within a test while retaining independent connections for concurrent transactions. Keep tests of connection lifetimes and physical database closure outside that fixture. For timing-sensitive scenarios, synchronize on observable progress and keep explicit pacing assertions where elapsed time is the contract.

The slow suite is everything marked `@pytest.mark.slow`, at module level (`pytestmark`), class level or test level. It covers tests that launch the pinned OpenCode binary (`~/.opencode/bin/opencode`), real process trees and pidfd lifecycles, real Landlock and bwrap confinement, private-launcher tmpfs teardown and wheel builds. `scripts/test-slow` runs at `nice 10`. GPU tests may live only in the slow suite, and only against tiny models. The suite currently has none. Native tests skip explicitly when the binary is unavailable.

The suites cover transaction rollback, replay and conflict, the single-pool weighted lottery and bounded-wait reservation (`Lottery`, `test_scheduler_fairness.py`), authenticated lifecycle, local-only stations, backend binding, single-controller exclusion, streaming receipts, native session adoption and worker relaunch while retaining a pause. The native daemon test (slow) runs three user turns through a scripted provider, including controller replacement and worker death, and opens a real PTY viewer whose closing leaves the worker alive. None of this is GPU performance evidence.

`examples/smoke.py` accepts --root, --endpoint, --model and --location, and checks a marker through a real provider in a tools-disabled private native session. It is assisted native execution, not autonomous-agent or native-GPU scheduling qualification.

Real hosted-provider behavior, GPU preemption throughput, memory pressure and corrupt-cache recovery, prolonged concurrency and tool-side-effect interruption still need qualification. Do not use live CointOS inhabitants, existing Telegram consumers or private/professional workspaces as fixtures.

The external Qwen4 serving repository's `serve/tests/test_scheduler_native_integration.py` (candidate `36492b8`) composes actual CointOS `model.step` backend defaults, `control_socket`, HTTP, serving adapter, `NativeBackend` and the GGUF tokenizer; only the engine is simulated. Run with `COINTOS_SCHEDULER_PATH` and both projects' Python dependencies. Require four cases without skips: valid/invalid optional settings crossed with supported/rejected penalties. Each must complete generation, preserve cursor/history, avoid duplicate prefill and visibly report defaults/fallbacks. The full serving suite passes 127 tests and 105 subtests. This is client/transport integration, not GPU or model-output qualification.
