# CointOS

CointOS is a Linux-native operating environment for persistent, event-driven AI agents. It gives long-lived agents their own identities, private knowledge trees, stations, messaging and event streams, so they can run reliably across restarts and stay confined to explicit workspace boundaries. CointOS can drive agents through externally hosted backends on its own, or use the standalone CointOS Scheduler for local and hosted inference.

The **CointOS Scheduler** (`cointos_scheduler`) is a pre-emptive, priority-weighted, time-slice based inference scheduler and KV-cache manager. It aims to create an impression of long-term parallelism by mimicking traditional CPU scheduling at much larger scales, including timescale. It is deliberately standalone for modularity: CointOS reaches it only through the public `cointos_scheduler.client` contract, and the scheduler runs with CointOS stopped or absent.

## What It Does

- **Persistent identities and one-job ephemera**: Run long-lived agents with their own private knowledge trees, subscriptions, and explicit pause/stop holds, and let them recursively spawn short-lived ephemeral child jobs with scoped grants and explicit completion reporting.
- **Pluggable event streams and semantic triggers**: Drive agents from filesystem watches, interval/calendar/cron timers, machine startup, Telegram bot updates, custom poll modules, or agent-created durable streams. Plain-English conditions can trigger two-stage evaluation where an ephemeral evaluator inspects evidence before emitting a derived event.
- **Durable execution with native sessions**: Each managed agent runs inside an independent OpenCode daemon whose canonical transcript and tool results survive controller restarts. Execution state, holds, input acceptance, and lifecycle transitions are persisted in SQLite WAL.
- **Stations and Linux confinement**: Separate where an agent works from who it is. Stations define working directories, tool grants, and filesystem boundaries enforced with Linux Landlock and optional bubblewrap (`bwrap`) root masking.
- **Local and hosted inference scheduling**: Route agents to hosted OpenAI-compatible APIs or local inference backends, including an optional standalone Halogen container engine with step-level preemption and KV-cache prefix reuse.
- **Live inspection and private local sessions**: Attach directly to a running native OpenCode TUI, monitor live event and lifecycle state from the terminal or authenticated local web dashboard, or launch `cointos-private` for a local-only OpenCode session backed by an in-memory database and `/dev/shm` tmpfs storage.

## Architecture

CointOS is split into two packages with a strict boundary. `cointos` is the CointOS environment: identities, stations, messaging and event policy. `cointos_scheduler` is the standalone CointOS Scheduler. CointOS consumes the scheduler exclusively through its authenticated HTTP client (`cointos_scheduler.client`) and never imports scheduler internals; a CointOS deployment with externally hosted agents needs no scheduler at all.

### `cointos_scheduler` — The CointOS Scheduler

`cointos_scheduler` is a pre-emptive, priority-weighted, time-slice based inference scheduler and KV-cache manager. It creates an impression of long-term parallelism by mimicking traditional CPU scheduling at much larger scales, including timescale. It is the sole authority for execution lifecycle state, native worker processes, and inference scheduling, with no identity or event policy of its own:

- **Controller and durable store** (`service.py`, `store.py`, `execution_status.py`): Exposes an authenticated HTTP API (`POST /instances`, `/inputs`, `/control`, `/status`, `/events` SSE lifecycle stream, `/metrics`) backed by SQLite WAL. Tracks queued, active, interrupted, and terminal states and preserves explicit holds across restarts.
- **Native workers and context projection** (`worker.py`, `context.py`, `processes.py`): Supervises independent OpenCode daemons, reconciles canonical transcripts and tool results on recovery, projects episode-anchored context windows for prefix-cache reuse, and cancels unattended interactive prompts automatically.
- **Station confinement** (`confinement.py`, `sandbox.py`): Enforces explicit path restrictions via Linux Landlock and masks forbidden directory roots with `bwrap` user/mount/PID namespaces.
- **Inference scheduling and local engine** (`scheduler.py`, `model.py`, `control_socket.py`, `native_http.py`, `engine.py`, `halogen_control.py`, `inference_control.py`): Supports both ordinary OpenAI-compatible request backends (`mode: "request"`) and step-preemption native backends (`mode: "step"`) supervised via `cointos_scheduler.engine`.
- **External and private local clients** (`local_client.py`, `private_session.py`, `privacy.py`): Allows independently running OpenCode clients to share the scheduler's local inference capacity via `driver: "external"` without persisting diagnostics.

### `cointos` — CointOS Identities, Stations, and Event Streams

`cointos` is the CointOS environment itself. It layers persistent agency and policy on top of an optional scheduler:

- **Identities, stations, and durable messaging** (`service.py`, `storage.py`, `context.py`, `grants.py`, `knowledge.py`): Manages persistent identities, private knowledge trees, station grants, caller-bound MCP tools, addressed agent-to-agent and user messaging, and ongoing user obligations.
- **Ephemeral jobs and lifecycle routing** (`spawning.py`, `parentage.py`, `job_lifecycle.py`, `lifecycle.py`, `execution.py`): Reconciles desired control intents against scheduler state, spawns recursive one-job children with parent-scoped idempotency, and routes completion, context-exhaustion, and worker-death events.
- **Event sources, streams, and semantic triggers** (`sources.py`, `cron.py`, `event_resources.py`, `scheduled_ephemera.py`): Polls filesystem snapshots, timezone-aware timers/cron schedules, Linux boot events, Telegram bots, and custom Python poll modules; supports agent-created streams and two-stage semantic evaluation.
- **Transports, interactive harnesses, and portability** (`transports.py`, `telegram.py`, `interactive_mcp.py`, `opencode_mcp.py`, `codex_mcp.py`, `bundles.py`, `handoff.py`): Handles external delivery, session-aware stdio MCP registration for OpenCode and Codex, and portable bundle import/export with guarded ownership handoff.
- **Operator visibility** (`dashboard.py`, `dashboard_session.py`, `monitor.py`, `trial.py`, `transcript_cli.py`): Provides the authenticated local web dashboard, terminal monitor, native TUI attachment, and `cointos` CLI.

## Install

### Prerequisites

- **OS**: Linux with a `systemd --user` session.
- **Python**: Python 3.11 or newer (`aiohttp>=3.10,<4` is installed automatically into `.venv`).
- **Native agent runner**: OpenCode installed at `~/.opencode/bin/opencode` (required for managed native workers and `cointos-private`).
- **Optional confinement**: `bwrap` (bubblewrap) on `PATH` when masking forbidden directory roots.
- **Optional local GPU engine**: `podman` and ROCm devices (`/dev/kfd`, `/dev/dri`) if running the standalone Halogen inference service (`cointos-inference.service`).

### Quickstart

From the repository root, run the installer:

```bash
./scripts/install
```

This creates `.venv`, installs `cointos` in editable mode, links CLI commands (`cointos`, `cointos-console`, `cointos-trial`, `cointos-service`, `cointos-scheduler`, `cointos-dashboard`, `cointos-private`) into `~/.local/bin`, and copies user systemd units into `~/.config/systemd/user/`.

To install, enable for boot startup, and restart an existing configured profile (preserving live native workers):

```bash
./scripts/install --profile NAME --enable --restart
```

Useful installer flags: `--skip-pip` skips editable reinstall when `.venv` is already current; `--restart-inference` also restarts `cointos-inference.service`.

To stage a new portable agent bundle into an independent profile:

```bash
./scripts/install-profile \
  --name NAME \
  --bundle BUNDLE.json \
  --endpoint URL \
  --model MODEL \
  --location local \
  --scheduler-port 4212 \
  --cointos-port 4222 \
  --enable
```

`install-profile` writes the profile's scheduler and CointOS configs, enables and starts `cointos-scheduler@NAME.service` and `cointos@NAME.service`, validates and imports the bundle, and leaves external event sources disabled until explicit activation. Pass `--api-key-env VAR` for hosted endpoints that read credentials from an environment variable.

### Running Without Systemd

Both services can also be started directly in the foreground:

```bash
cointos-scheduler serve --root ~/.local/state/cointos-scheduler/NAME --config examples/runtime.json --port 4210
cointos-service serve --root ~/.local/state/cointos/NAME --config examples/events.json --port 4220
```

Defaults are `127.0.0.1:4210` for `cointos-scheduler serve` and `127.0.0.1:4220` for `cointos-service serve`.

## Configuration and Profiles

Each named profile `NAME` keeps its configuration and scheduler/CointOS state separated under XDG user directories:

| Purpose | Path |
| --- | --- |
| Scheduler backend config | `~/.config/cointos-scheduler/NAME.json` |
| Scheduler service environment (`COINTOS_SCHEDULER_PORT`) | `~/.config/cointos-scheduler/NAME.env` |
| Optional Halogen engine config | `~/.config/cointos-scheduler/inference.json` |
| CointOS service config (`scheduler_url`, `scheduler_token_file`, `global_tree`) | `~/.config/cointos/NAME.json` |
| CointOS service environment (`COINTOS_PORT`) | `~/.config/cointos/NAME.env` |
| Scheduler SQLite state, auth token, and worker instances | `~/.local/state/cointos-scheduler/NAME/` |
| CointOS SQLite state, auth token, identities, and ephemera | `~/.local/state/cointos/NAME/` |

Starter templates live in `examples/`:

- `examples/runtime.json`: OpenAI-compatible local and hosted request backends (`api_key_env` keeps provider keys controller-side and out of worker processes).
- `examples/runtime-native.json` and `examples/inference.json`: Step-preemption local backend (`cointos_scheduler.control_socket`) paired with the standalone Halogen container on port `8731`.
- `examples/events.json` and `examples/identity.json`: Minimal CointOS service and identity definitions.

Identities marked `local_only` reject hosted inference backends and constrain semantic evaluators to local backends as well. Optional privacy policies (`privacy: {diagnostics: false, completed_turns: "retain" | "discard"}`) suppress diagnostic log copies and reclaim SQLite space while retaining unfinished work.

## Day-to-Day Operation

The `cointos` CLI (also installed as `cointos-console` and `cointos-trial`) manages services, identities, and live views for a profile:

```bash
# Inspect identities, event sources, scheduler instances, and deliveries
cointos status --profile NAME

# Check service HTTP health, PIDs, RSS memory, and host memory
cointos health --profile NAME

# Start, restart, stop, or enable user units (CointOS, scheduler, inference, messenger, sidecar, all)
cointos start --profile NAME
cointos restart cointos --profile NAME
cointos stop --profile NAME

# Pause or resume a persistent identity (explicit holds survive restarts)
cointos pause --identity ID --profile NAME
cointos resume --identity ID --profile NAME

# Attach to a live native OpenCode session or open the terminal monitor
cointos tui --identity ID --profile NAME --popup
cointos monitor --identity ID --profile NAME --popup
cointos tui --job JOB_ID --profile NAME

# Inspect transcripts, turn logs, user replies, or systemd journals
cointos transcript --identity ID --profile NAME --format markdown
cointos log --identity ID --profile NAME --limit 20
cointos logs cointos --profile NAME --lines 100
cointos replies --profile NAME
```

### Local Dashboard and Private Sessions

- **Web dashboard**: Run `cointos-dashboard --profile NAME`. It requests a short-lived one-time login ticket from the local CointOS controller and opens `http://127.0.0.1:<port>/dashboard` in your browser without placing bearer tokens in URLs.
- **Private local client**: Run `cointos-private [--url http://127.0.0.1:4210] [--root PATH] [--backend NAME]` to launch a standalone OpenCode session locked to a local scheduler backend with an in-memory database (`OPENCODE_DB=:memory:`) and `/dev/shm` tmpfs storage that is cleaned up on exit.
- **Direct API calls**: Use `cointos-scheduler call ACTION --token-file PATH [--url URL] [--json BODY]`, `cointos-scheduler attach INSTANCE --root PATH`, and `cointos-service call ACTION --token-file PATH [--url URL] [--json BODY]` for low-level inspection and scripting.

## Development and Tests

Run the consolidated suites using the repository virtual environment:

```bash
.venv/bin/python -m unittest discover -s tests/scheduler -p 'test_runtime.py'
.venv/bin/python -m unittest discover -s tests/cointos -p 'test_events.py'
```

To run an opt-in end-to-end smoke test against a real OpenAI-compatible endpoint with a native OpenCode worker and generated workspace content:

```bash
.venv/bin/python examples/smoke.py \
  --root /tmp/cointos-smoke \
  --endpoint http://127.0.0.1:13305/api/v1 \
  --model YOUR_MODEL \
  --location local
```

Maintained design specifications and operational procedures live in `.knowledge/` (including `where/am/i.md`, `what/is/the/spec.md`, and `what/is/the/plan.md`). Legacy CointOS v1 is preserved in git history on branch `archive/v1` (tag `archive/v1-final`).

## Repository Layout

```text
cointos/           CointOS: identities, ephemera, stations, event sources, MCP transport, dashboard, CLI
cointos_scheduler/   Standalone CointOS Scheduler: execution controller, native workers, confinement, inference scheduler
scripts/         install, install-profile, update-telegram-tools
systemd/         User service units (cointos@, cointos-scheduler@, inference, repair, messenger, health sidecar)
examples/        Sample scheduler/CointOS/identity configs and bootstrap/smoke scripts
templates/       Reference prompt templates
tests/           cointos/ and scheduler/ test suites
.knowledge/      Maintained knowledge tree (orientation, specification, procedures, plan)
pyproject.toml   Package metadata and console entry points
setup.py         Build hooks bundling .knowledge leaves into distributions
```

## Status and Scope

CointOS is under active development and targets single-host Linux workstations and servers running persistent local or hybrid-hosted agents. It is intentionally **not** a multi-tenant cloud service, a distributed cluster scheduler, or a hosted SaaS control plane. Automated tests exercise CointOS and CointOS Scheduler mechanisms using temporary SQLite state and scripted providers; hardware GPU throughput and sustained external-provider outages are qualified separately.

## License

No `LICENSE` file is currently included in this repository. All rights remain reserved until a license is added.
