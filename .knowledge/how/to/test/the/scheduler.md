---
status: green
revised_at: "2026-11-25T14:00:06+11:00"
---

Run `.venv/bin/python -m unittest discover -s tests -v` from this repository. Tests use temporary SQLite roots, generated workspaces, HTTP providers and Unix-control fixtures. Native-runner tests require the pinned OpenCode executable and skip explicitly when unavailable.

The suite covers transaction rollback, replay/conflict, lottery priorities, authenticated lifecycle, local-only stations, backend binding, single-controller exclusion, actual Landlock read/write denial outside granted paths, streaming receipts, native session adoption and worker relaunch while retaining a pause. The native daemon test executes three user turns through a scripted provider, including controller replacement and worker death. It checks the same session and no duplicate user turns. The same native test opens a real PTY viewer, reads the retained assistant output, closes only that client and verifies that the worker survives without another provider request. tests/test_native_control.py validates the Gufo adapter against a real Unix socket fixture, including safe steps, residents, shared prefix checkpoints and namespaced spill/unspill. It is not GPU performance evidence.

examples/smoke.py accepts --root, --endpoint, --model and --location, creates a tools-disabled private native session and checks a marker through a real provider. It deletes the generated execution on exit and retains a summary under the supplied root. The local shared OpenAI gateway smoke completed successfully with the expected marker; this is assisted native execution with generated content, not autonomous-agent or native-GPU scheduling qualification.

Real hosted-provider behavior, dedicated GPU preemption throughput, memory pressure/corrupt-cache recovery, prolonged concurrency and tool-side-effect interruption need further qualification. Do not use live CointOS inhabitants, existing Telegram consumers or private/professional workspaces as fixtures.
