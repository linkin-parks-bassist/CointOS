---
status: green
revised_at: "2026-12-03T03:15:45+00:00"
---

Run `scripts/test` for the quick suite and `scripts/test-slow` for the slow suite. Extra pytest arguments pass through, for example `scripts/test tests/cointos/test_priorities.py`. `pyproject.toml` sets pytest's default to `-m 'not slow'`, and `.venv/bin/python -m pytest -m '' tests` runs everything.

The quick suite uses only synthetic, instant model simulations: in-process generated HTTP providers, temporary SQLite roots, generated workspaces and Unix-control fixtures. It never launches real OpenCode, never touches the GPU and never contacts live services. `tests/conftest.py` fails a quick run if any quick test takes longer than `COINTOS_QUICK_LIMIT` seconds (default 0.1) and lists those tests. The fix is to make the test synthetic or mark it `@pytest.mark.slow` deliberately.

The slow suite is everything marked `@pytest.mark.slow`, at module level (`pytestmark`), class level or test level. It covers tests that launch the pinned OpenCode binary (`~/.opencode/bin/opencode`), real process trees and pidfd lifecycles, real Landlock and bwrap confinement, private-launcher tmpfs teardown and wheel builds. `scripts/test-slow` runs at `nice 10`. GPU tests may live only in the slow suite, and only against tiny models. The suite currently has none. Native tests skip explicitly when the binary is unavailable.

The suites cover transaction rollback, replay and conflict, the single-pool weighted lottery (`Lottery`), authenticated lifecycle, local-only stations, backend binding, single-controller exclusion, streaming receipts, native session adoption and worker relaunch while retaining a pause. The native daemon test (slow) runs three user turns through a scripted provider, including controller replacement and worker death, and opens a real PTY viewer whose closing leaves the worker alive. None of this is GPU performance evidence.

`examples/smoke.py` accepts --root, --endpoint, --model and --location, and checks a marker through a real provider in a tools-disabled private native session. It is assisted native execution, not autonomous-agent or native-GPU scheduling qualification.

Real hosted-provider behavior, GPU preemption throughput, memory pressure and corrupt-cache recovery, prolonged concurrency and tool-side-effect interruption still need qualification. Do not use live CointOS inhabitants, existing Telegram consumers or private/professional workspaces as fixtures.
