# CointOS

CointOS is an event driven agent management system for {persistent, ephemeral} x {local, hosted} agents.

Each agent has a stable identity, a private knowledge tree it keeps notes in, a set of event streams it subscribes to, and a mailbox for messages from you and from other agents. Event streams are daemon-managed streams of packets, called events, which are injected as json into an agent's context when it arrives from the stream - waking it if it had become idle. Each agent has a set of event streams they subscribe to, and they can add and remove from this set voluntarily, and create or delete their own event streams. The kinds of 'events' admitted by CointOS are quite flexible: they can be time-based, such as, say, an event that fires every hour on the dot, or just once after a countdown, they can be watches: fire if a new file is added to this folder. Fire if a specific agent completes its turn. Fire if i get a new email. Agents can even manually fire events, creating the possibility of a two-stage event: if an event is not triggered by a simlpe rule, an agent could span triggered by any *preconditions* there of, and then decide for itself when the even needs to fire, waking another agent.

In this way one can create rather complex, responsive systems that carry out all sorts of tasks in a coordinated manner. Combining with *knowledgetrees*, agents are supplied with full-fidelity, permanent, ~zero-cost-lookup, autonomously maintained memory and configuration, so CointOS agents have, in effect, perfect memory, and can be configured, individually, to behave in any manner the user sees fit. In addition to persistent agents with identities, CointOS also has the *drones* of the hive: *ephemera*, identityless agents that appear temporarily simply to complete a task. CointOS agents, including ephemera, have the ability to spawn ephemera at will, allowing for delegation, parallelism, swarming, all of that kind of stuff.

## Resource use

The maintainer owns CPU, network, database and disk overhead across idle operation, active work and recovery. Avoid unnecessary wakeups, connections, SQL reads and SSD writes. Measure required model reads separately. Clean up temporary data through existing lifecycle hooks while preserving delivery, recovery and retained sessions. The [resource policy](.knowledge/how/must/cointos/limit/resource/use.md) defines the review criteria.

## Session retention

Ephemeral jobs expire after 24 hours of inactivity by default. Persistent agents keep their current session, including when stopped. Once a successor takes over, the old session and its transcript expire after 14 days from the later of retirement and the last stop or deletion. The half-hourly sweep skips busy workers and sessions without a recorded stop or deletion.

## Public-contact identities

Operators can configure persistent identities as `public_contacts` on `agent.messages` in local profile configuration (outside this repository). Local-only, provider-restricted, sandboxed, and narrowly tooled agents with CointOS MCP access can message configured public contacts and receive correlated replies (`reply_to`) without exposing unrelated events, files, or conversation history. CointOS itself is model-agnostic; identity definitions, backend choices, and maintainer setups live in local configuration rather than in the core repository.

## Concepts

**Identities** are the persistent agents. An identity outlives any process, scheduler handle or native session that happens to be running it, so its knowledge, subscriptions and holds carry over when the backing worker is replaced. Pausing or stopping an identity is an explicit hold that survives restarts.

**Ephemera** are one-job agents with no persistent identity. An identity can spawn one to do a piece of work, ephemera can spawn their own children, and each job reports a result to its parent when it finishes. Grants to the parent's knowledge and tools are scoped per job.

**Stations** describe where an agent works: a working directory, the tools and MCP servers it has, and any filesystem limits. A station is separate from the identity, so one agent can move between stations and several agents can share one. Access is permissive by default. Explicit restrictions are enforced with Linux Landlock, and protected directories can be hidden entirely with bubblewrap (`bwrap`).

**Sporadic self-wakes** are off by default. Include `"self_wake": true, "self_wake_per_day": 16` when creating a persistent identity or POST `{"self_wake": true, "self_wake_per_day": 16}` to `/identities/ID/self-wake` as an administrator. GET returns both settings and `self_wake_used_24h`, the number of wakes published in the preceding 24 hours. The budget defaults to 8 and accepts integers from 0 to 1440. POST `{"self_wake": false}` to stop sampling without resetting either the budget or usage.

Idle agents can wake throughout the day. The chance rises as the time since the last wake approaches the target spacing (90 minutes for 16 wakes). Quiet nights get higher odds. Recent turns, GPU activity, system load and scheduler pressure reduce the chance, so the budget is a ceiling. Existing holds still apply. The queued `self.wake` prompt asks agents to investigate quietly and report only real problems or noteworthy results. Prefer hosted backends during the day and local ephemera overnight (23:00–07:00 host local time). Run multi-hour local jobs only overnight.

**Event streams** carry everything that wakes an agent. Built-in sources cover filesystem watches, interval, calendar and cron timers, machine startup, Telegram bots and custom Python poll modules, and agents can create their own durable streams and publish into them. A subscription can also carry a plain-English condition. In that case CointOS first launches a short-lived evaluator agent to check the evidence, and only a confirmed report produces the event that wakes the subscriber. Subscriptions can set `require_ack: true`: each delivered event then carries a delivery ID and stays in that subscription's durable queue until the receiving agent calls `ack_event(delivery_id)`. Unacknowledged deliveries replay after a crash, controller restart, or context-exhaustion replacement, and acknowledgement is always per subscription rather than per stream.

Persistent agents can call `refresh_context(id, handoff)` after saving their remaining plan. CointOS waits while the current turn is measurably working; if that turn can no longer finish, it binds a fresh session from the saved handoff and automatically continues. One context controller owns pressure warnings, event holds and refresh; a context hold persists until the continuation is admitted.

Parents can inspect their own child jobs and read selected transcript turns. An existing child can report completion while its parent is paused.

**Backends** are where inference happens. A backend can be any OpenAI-compatible endpoint, hosted or local, served by ordinary requests. A local engine that supports step-level control, such as the bundled Halogen container, additionally lets the scheduler pre-empt generation and reuse KV-cache prefixes. An identity can be restricted to local providers, which also keeps its semantic evaluators on local backends.

You can watch all of this live. `cointos tui` attaches to an agent's running OpenCode session, `cointos monitor` shows its events and lifecycle in the terminal, and an authenticated local web dashboard shows queues, generation speed and GPU memory across all agents. `cointos-private` starts a standalone OpenCode session on the local scheduler that keeps its database in memory and its files in `/dev/shm`, so nothing from it is written to disk.

## How the code is organised

`cointos_scheduler/` owns execution. `service.py` is the HTTP controller and `store.py` its SQLite WAL store, which together are the single authority on whether an agent's work is queued, active, interrupted or finished. `worker.py` supervises the OpenCode daemons and reconciles their transcripts after a crash, `context.py` builds the context window each agent sees so that cache prefixes stay reusable, `scheduler.py` decides who generates next, and `control_socket.py`, `engine.py` and `halogen_control.py` drive the step-capable local engine. `confinement.py` and `sandbox.py` apply Landlock and `bwrap`. `local_client.py` and `private_session.py` let independently launched OpenCode clients share the scheduler's local capacity.

Set `"stream_log": false` in the scheduler profile JSON to skip model chunk recording and worker stream logging. At controller startup this applies to existing workers too. Live model HTTP delivery continues. Instance event subscribers and cursor replay lose streamed text and reasoning. Lifecycle signals, tool timing without command or result payloads, and final results for jobs that complete on turn end remain available. Native sessions and disk-backed model snapshots follow their own policies. Repeated model requests may run again. Existing rows age out normally. The default is true, subject to instance privacy settings.

Worker and native-server crash recovery share one durable counter. Three consecutive failures stop automatic restarts and publish `daemon.crash_loop` to lifecycle subscribers and the health sidecar; explicit resume permits another attempt. Scheduler configuration can set `worker_crash_limit` and `worker_stable_seconds` (default 60 seconds of healthy operation before clearing prior failures).

`cointos/` owns policy. `service.py` holds identities, subscriptions, messaging and the MCP tools agents call, `sources.py`, `cron.py` and `self_wake.py` produce events, `event_resources.py` manages agent-created streams, and `execution.py` turns what CointOS wants each agent to be doing into commands for the scheduler. `spawning.py`, `parentage.py` and `job_lifecycle.py` handle ephemera, `telegram.py` and `transports.py` deliver messages outside the machine, `bundles.py` and `handoff.py` export and import agents between installations, and `dashboard.py`, `monitor.py` and `cli.py` provide the operator views.

`cointos_router/` is a standalone helper for provider policy and backend selection. For agent-tool spawns, choose an exact permitted backend ID from `list_backends`, including for local work. Enable `require_explicit_spawn_backend` to enforce this at profile admission. For hosted delegation, call `list_backends(budget=true)` in the intended station and pass a concrete backend ID to `spawn_ephemeral`. The catalog combines live provider allowances with reference token prices, scoped to the caller's grants and target station. For a usage question, `get_provider_usage(provider="openai")` returns the remaining percentage, window and reset time directly. Omit `provider` for all visible providers. The budgeted catalog also returns usage first and beside each backend. Read `how to route subagents` in the knowledge tree for the decision flow and editable preferences.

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

This creates `.venv`, installs `cointos` in editable mode, links CLI commands (`cointos`, `cointos-console`, `cointos-trial`, `cointos-service`, `cointos-scheduler`, `cointos-dashboard`, `cointos-private`, `cointos-sudo`) into `~/.local/bin`, and copies user systemd units into `~/.config/systemd/user/`.

For explicitly authorized privileged work on the `cointel` profile, announce the action before invoking `cointos-sudo --remote --reason "why root is needed" COMMAND [ARG ...]`. The privileged command runs on the host outside native filesystem masks. Its working directory and complete argument vector appear in paired Hub and the signed-in dashboard, so keep secrets out of both. Review scripts separately because the approval covers the invocation, not the contents of a file.

1. From a trusted interactive terminal on the host (SSH with a TTY works), run `~/.local/bin/cointos-sudo --enroll`. The host needs systemd user services, `/usr/bin/python3` with PyGObject and Secret 1, and an unlocked default GNOME keyring. Sudo validates the password locally before Secret Service stores it. **Other processes with access to that unlocked keyring can read the credential.** Use `--status` to check enrollment or `--forget` to remove it.
2. Open **Review root access** in paired Hub or **Authenticate** after signing in with `cointos-dashboard --profile cointel`. The cointelamateur chat carries a generic alert so command details stay in the review surface.
3. Within five minutes, tap **Approve** or **Deny**. Never send the sudo password to either interface. Only the first decision counts. If the controller restarts, issue a fresh request.

Before restarting, coordinate with active editors so imported modules contain complete, tested, committed changes. Editable installs import the working tree, and restarting the scheduler also restarts its dependent CointOS controller. Afterward, verify new lifecycle facts advance the push cursor and affected requests make actual progress.

To install, enable for boot startup, and restart an existing configured profile (preserving live native workers):

```bash
./scripts/install --profile NAME --enable --restart
```

Useful installer flags: `--skip-pip` skips editable reinstall when `.venv` is already current; `--restart-inference` also restarts `cointos-inference.service`. Both `--restart` and `--restart-inference` declare a maintenance window for the units they restart, so in-flight native turns that reconnect after the restart do not raise inference alerts.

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

To use idle GPU time for a checkpointable host command, run this from its working directory:

```bash
root=~/.local/state/cointos-scheduler/NAME
cointos-scheduler background --root "$root" submit --id run42 -- /opt/train/bin/python train.py --resume
cointos-scheduler background --root "$root" list
cointos-scheduler background --root "$root" stop run42
```

Local inference demand triggers SIGTERM followed by forced cleanup after the configured grace period. VRAM release can lag process exit. When idle time returns, the scheduler starts the command again, so the command must restore its own progress. See the [background API and settings](.knowledge/how/to/run/background/gpu/commands/with/the/scheduler.md).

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

Each logical agent has one durable backend policy owned by `cointos/backend_access.py`. Creation consumes an explicit `allowed_providers` declaration or a station default once; children inherit their immediate parent's canonical policy. Timers, receipts, station updates and controller reconciliation cannot change that grant. Administrators inspect or explicitly replace it with `GET` or `PUT /identities/ID/backend-policy` (or `/ephemera/ID/backend-policy`), using a body such as `{"providers":["local","github-copilot"]}`. A null provider list is unrestricted. Event disclosure labels continue to protect particular content independently of backend grants. Optional privacy policies (`privacy: {diagnostics: false, completed_turns: "retain" | "discard"}`) suppress diagnostic log copies and reclaim SQLite space while retaining unfinished work.

## Day-to-Day Operation

For an operator-approved service outage, open a time-limited window before stopping the named services. The sidecar records expected downtime locally and continues to diagnose crashes and unrelated failures.

```sh
cointos maintenance begin cointos scheduler inference --seconds 600 --reason "Gufo decode benchmark"
cointos maintenance status
# Stop the named units, run the benchmark, then restore and verify the services.
cointos maintenance end
```

The window belongs to the selected `--profile`. It expires independently of the benchmark process. The command uses the user systemd manager on standalone installations. With the protected guardian installed, it requests authorization from the system manager. Update the installed guardian snapshot when upgrading from a version predating maintenance support.

The `cointos` CLI (also installed as `cointos-console` and `cointos-trial`) manages services, identities, and live views for a profile:

```bash
# Inspect identities, event sources, scheduler instances, and deliveries
cointos status --profile NAME

# Check service HTTP health, PIDs, RSS memory, and host memory
cointos health --profile NAME

# Start, restart, stop, or enable user units (CointOS, scheduler, inference, messenger, sidecar, all)
# restart declares a maintenance window and waits for health, so retrying native turns
# that reconnect after a planned stop do not raise inference alerts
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
- **Agent chat**: From an authorized loopback dashboard choose **Chat** (`/dashboard/chat`). Select an agent to see its latest 100 messages, including Telegram messages tracked for that agent. Choose **Load older messages** at the top of the thread to page back without losing your place. Live updates and reconnects preserve loaded history. Replies addressed to workers appear on the worker page rather than the sender’s page. Select a one-line agent-to-agent message to expand it in place. Messages involving you or a mailbox appear in full. Open **Finished agents** for past work. Enter sends and Shift+Enter inserts a line break. Persistent agents can use `reply(message_ids=["evt_…"], text=...)` to answer the originating dashboard mailbox or worker. Use separate calls for different conversations. Agents with permission can also answer web messages using `send_message(to="mailbox:dashboard-chat", text=...)`; Telegram replies keep their existing route.
- **Browser preview**: The optional `chat_preview` profile object sets `host` (the full Serve DNS name) and `login` (one exact Tailscale login). Serve HTTPS to `unix:<absolute profile state directory>/chat.sock` on Linux. Only the system tailscaled process can present the identity headers on this socket. Open `/dashboard/chat` in Chrome and choose **Add to Home screen → Install**. Only icons enter the offline cache. This separate preview uses Tailscale and HTTPS. The browser UI has no phone approval or transcript controls.
- **Android Hub**: Connect Tailscale as the configured owner and open Hub. Home connects automatically. Settings → Server offers a custom HTTPS origin, diagnosis and a pinned address option that retains the certificate hostname. Older unpaired installations need the owner download below once. The foreground app checks root reviews every three seconds. Select a persistent agent to see its ephemeral agents, chat and calendar. Chat follows live messages while resumed and restores the latest 100 on reconnect. **Transcript** shows retained turns, tools and thinking markers; **Messages** returns to your draft.
- **Dictation**: Hold the microphone or slide up to lock it. The composer previews your words as you speak. A pause of about 0.8 seconds sends the current phrase while the microphone stays on. The first phrase includes your draft. A small mic marks dictated messages in the conversation. Release or tap Finish to send the remainder. Slide left or tap Discard to drop only unsent speech; earlier messages stay sent. If delivery fails, Hub keeps each finished message as a draft for that server and retries in order with the same message ID, including after reopening the app.
- **Local transcription**: The phone spools 16 kHz mono PCM16 to a private temporary file while sending incremental `audio/pcm` blocks over paired `POST dictate?live=…`. Silero keeps accepting audio while resident Parakeet decodes phrase boundaries and the latest preview. A lost reply retries the same chunk with a fresh paired exchange. Only a missing stream requires replay from the last confirmed boundary, without intermediate previews. The file-only `POST dictate` path for older clients accepts up to 30 minutes.
- **Instant opening**: Hub displays the last synced agent list and recent messages from private app storage while reconnecting. Switching servers clears this cache.
- **Message notifications**: Enable in Settings and allow Android notifications. Hub requests a paired `inbox` check after 10–15 seconds while interactive or 30–45 seconds while asleep. On Android 12+, an inexact alarm requests an expedited check if jobs stall. During deep sleep it requests subsequent checks nine minutes apart. Android can defer delivery under power restrictions. A 15-minute periodic job restores missed scheduling. Hub groups alerts for `user` and `mailbox:dashboard-chat` by conversation. High-importance message alerts show the sender and preview in a heads-up banner when Android allows it. Tap a message to open its chat. After force-stop, relaunch Hub to resume checks.
- **Background updates (build 12+)**: On Android 12 or later, open Hub and enable **Allow from this source** on the Android screen for CointOS Hub. Reopen it via Hub → Settings → Allow Hub updates. Hub checks on resume and requests periodic checks every 15 minutes when connected, subject to Android scheduling. It uses the built-in owner HTTPS origin, not custom chat servers, because the debug signing key is public. Hub checks package, build, size and SHA-256 before submitting the self-update to Android. If Android requires confirmation, including on Android 8–11, use Hub → Settings → Confirm installation.
- **Settings** shows the installed version, update status, **Check now** and the server connection. For a phone without a working updater, download the signed APK from `/dashboard/chat/app/download` on your owner-only Serve origin and verify it before installing. **Scheduling and service health** shows delivery counts, memory and queue status. Review edits to turn length and batch sizes before applying them. **Advanced → Expert** explains the remaining host limits without granting write access. Per-agent settings show context pressure, event sources, access rules and permitted delegation models.
- **Configure → Orientation** edits the agent’s `where/am/i.md` source for its next startup. **Manage agent** controls execution, delegation, models, schedules, automatic check-ins and local slots. Dashboard → **Adjust scheduling** changes local batch sizes and time slices. Graphs use scheduler pushes while hardware gauges refresh separately. These operator actions use the owner channel described below.
- **Public descriptions**: Supply `public_purpose` when scheduling. Optional `hub-labels.json` in the profile state directory maps exact IDs to one-line public descriptions under `agents` and `schedules`. Use at most 160 characters. These descriptions appear on the dashboard and in chat projections. Keep private instructions out.
- **Private local client**: Run `cointos-private [--url http://127.0.0.1:4210] [--root PATH] [--backend NAME]` to launch a standalone OpenCode session locked to a local scheduler backend with an in-memory database (`OPENCODE_DB=:memory:`) and `/dev/shm` tmpfs storage that is cleaned up on exit.
- **Direct API calls**: Use `cointos-scheduler call ACTION --token-file PATH [--url URL] [--json BODY]`, `cointos-scheduler attach INSTANCE --root PATH`, and `cointos-service call ACTION --token-file PATH [--url URL] [--json BODY]` for low-level inspection and scripting.

### Android channel trust boundary

The exact configured Tailscale login grants operator authority. Any client using that identity can speak the protocol, approve pending sudo commands and read retained tool output. Remove lost devices from the tailnet. The public debug signer cannot prove APK provenance, so verify the initial download independently. Both requests pass the owner-only Serve socket check. The TLS terminator sees the session key and must be trusted. Hub never sends a controller token or falls back to plaintext.

`GET /dashboard/chat/paired` with `X-Hub-Channel: session` returns a single-use 32-byte challenge valid for one minute followed by a fresh 32-byte session key over HTTPS. Neither side persists the key. For older clients without that header, the controller returns only the challenge and reads their existing `hub-device.key` at POST time. POST echoes the challenge followed by AES-256-GCM records (big-endian uint32 length, random 12-byte nonce, ciphertext and 16-byte tag). Record zero authenticates the encrypted request header against `header || challenge || uint32(0)`. Request body and response use `body` and `reply` respectively, followed by the challenge, request header nonce and record index as associated data. Response zero carries the status. Data records start at one, cover up to 64 KiB each and end with an authenticated empty record. Replays fail across restarts because outstanding challenges live only in controller memory. This framing has interoperability tests, not an independent protocol audit.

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
cointos_router/      Standalone backend selection policy: provider privacy, resource pressure, task classification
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

CointOS is under active development. It is built for one Linux workstation or server that runs persistent agents on local models, hosted APIs or a mix of both, and it has no support for multiple tenants or for scheduling across several machines. Automated tests exercise CointOS and CointOS Scheduler mechanisms using temporary SQLite state and scripted providers; hardware GPU throughput and sustained external-provider outages are qualified separately.

## License

No `LICENSE` file is currently included in this repository. All rights remain reserved until a license is added.
