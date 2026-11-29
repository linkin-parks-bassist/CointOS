# CointOS

CointOS consolidates the commanded agent execution runtime (`agent_runtime`) and the persistent identity and event layer (`agent_events`) into a single repository and Python distribution.

## Install

Run the unified installer from this directory:

```bash
./scripts/install
```

That creates `.venv`, installs the editable `cointos` package (providing both `agent_runtime` and `agent_events`), installs CLI commands into `~/.local/bin`, and installs user systemd units into `~/.config/systemd/user/`.

To install, enable for boot startup, and restart an existing profile (such as `cointel`) while preserving live native workers:

```bash
./scripts/install --profile cointel --enable --restart
```

To stage a new portable bundle into an independent profile:

```bash
./scripts/install-profile --name NAME --bundle BUNDLE.json --endpoint URL --model MODEL --location local|hosted --runtime-port 4212 --events-port 4222 --enable
```

## Components

- `agent_runtime`: Commanded persistent agents, independent OpenCode daemons, Landlock/bubblewrap station confinement, local Halogen step-preemption engine (`agent_runtime.engine`), hosted OpenAI-compatible inference, and external/private local clients (`agent-private`, `agent_runtime.local_client`).
- `agent_events`: Persistent identities, recursive one-job ephemera, stations, addressed messaging, pluggable event sources (filesystem, clock, startup, Telegram, custom streams), semantic triggers, dashboard (`http://127.0.0.1:4222/dashboard`), and profile console (`cointos` / `agent-console`).

## Day-to-Day Operation

- `cointos status` (alias: `agent-console status`) inspects the default `cointel` profile (`--profile NAME` for others).
- `cointos tui --identity ID --popup` attaches to a retained native OpenCode session; `cointos monitor --identity ID --popup` opens live event/status monitoring.
- `agent-dashboard` opens the authenticated local dashboard.
- `agent-private` starts a private local OpenCode client backed by the runtime's local inference engine with tmpfs-only storage.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests/runtime -p 'test_*.py'
.venv/bin/python -m unittest discover -s tests/events -p 'test_*.py'
```

## Knowledge Tree

Maintained design and procedures live in `.knowledge/`: [orientation](.knowledge/where/am/i.md), [specification](.knowledge/what/is/the/spec.md), and [plan](.knowledge/what/is/the/plan.md). Legacy CointOS v1 is preserved in git history under branch `archive/v1` (tag `archive/v1-final`).
