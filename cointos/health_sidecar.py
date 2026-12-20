#!/usr/bin/env python3
"""Independent CointOS health sidecar event stream and diagnostic agent launcher.

Runs completely outside cointos and cointos-scheduler (no systemd Requires/PartOf),
writes its own durable JSONL event stream (~/.local/state/cointos-health/events.jsonl),
optionally mirrors events into CointOS stream `system.health` when reachable, and
launches an independent diagnostic agent to investigate, safely remediate, and notify
the operator through the configured messenger when appropriate.

Deployment-specific settings (profile, URLs, diagnostic model, bot name) are loaded
from ~/.config/cointos/health-sidecar.json (or COINTOS_HEALTH_* environment variables),
keeping personal setup completely outside the repository.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import select
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

LOG = logging.getLogger("cointos-health-sidecar")
STOP_EVENT = threading.Event()

HOME = Path.home()
REPO_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_FILE = Path(os.environ.get("COINTOS_HEALTH_CONFIG", str(HOME / ".config/cointos/health-sidecar.json")))


def _load_sidecar_config(path: Path = DEFAULT_CONFIG_FILE) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_CFG = _load_sidecar_config()
DEFAULT_PROFILE = os.environ.get("COINTOS_PROFILE", str(_CFG.get("profile") or "default"))
DEFAULT_STATE_DIR = Path(os.environ.get("COINTOS_HEALTH_STATE_DIR", str(HOME / ".local/state/cointos-health")))
DEFAULT_EVENTS_URL = os.environ.get("COINTOS_URL", str(_CFG.get("events_url") or "http://127.0.0.1:4222"))
DEFAULT_EVENTS_TOKEN_FILE = HOME / f".local/state/cointos/{DEFAULT_PROFILE}/token"
DEFAULT_EVENTS_DB = HOME / f".local/state/cointos/{DEFAULT_PROFILE}/events.sqlite3"
DEFAULT_RUNTIME_URL = os.environ.get("COINTOS_SCHEDULER_URL", str(_CFG.get("scheduler_url") or "http://127.0.0.1:4212"))
DEFAULT_RUNTIME_TOKEN_FILE = HOME / f".local/state/cointos-scheduler/{DEFAULT_PROFILE}/token"
DEFAULT_RUNTIME_DB = HOME / f".local/state/cointos-scheduler/{DEFAULT_PROFILE}/state.sqlite3"
DEFAULT_SCHEDULER_CONFIG = Path(os.environ.get("COINTOS_SCHEDULER_CONFIG", str(HOME / f".config/cointos-scheduler/{DEFAULT_PROFILE}.json")))
DEFAULT_COINTOS_CONFIG = Path(os.environ.get("COINTOS_CONFIG", str(HOME / f".config/cointos/{DEFAULT_PROFILE}.json")))
DEFAULT_HALOGEN_URL = os.environ.get("COINTOS_HALOGEN_URL", str(_CFG.get("halogen_url") or "http://127.0.0.1:8731/health"))
DEFAULT_MESSENGER_URL = os.environ.get("COINTOS_MESSENGER_URL", str(_CFG.get("messenger_url") or "http://127.0.0.1:4225"))
DEFAULT_MESSENGER_TOKEN_FILE = HOME / ".local/state/cointos-messenger/token"
DEFAULT_BOT = os.environ.get("COINTOS_HEALTH_BOT", str(_CFG.get("bot") or "default"))
DEFAULT_OPENCODE_BIN = os.environ.get("COINTOS_OPENCODE_BIN", str(HOME / ".local/bin/opencode"))
DEFAULT_DIAG_MODEL = (os.environ.get("COINTOS_HEALTH_MODEL") or str(_CFG.get("diagnostic_model") or "")).strip()
DEFAULT_ESCALATION_MODEL = (os.environ.get("COINTOS_HEALTH_ESCALATION_MODEL") or str(_CFG.get("escalation_model") or DEFAULT_DIAG_MODEL)).strip()

HEALTH_STREAM = "system.health"
PROBE_STREAM = "system.health.probe"
PSI_STALL_THRESHOLD_US = 500_000
PSI_WINDOW_US = 2_000_000
PRESSURE_VMSTAT_KEYS = frozenset({
    "pswpin", "pswpout", "pgmajfault", "oom_kill",
    "pgscan_direct", "pgscan_kswapd", "pgsteal_direct", "pgsteal_kswapd",
    "workingset_refault_anon", "workingset_refault_file",
    "compact_stall", "compact_fail", "compact_success",
    "compact_daemon_wake", "allocstall_normal", "allocstall_movable",
})

# Alert priority tiers (critical > high > advisory). The tier decides both
# escalation (critical outages must never be cooldown-suppressed) and the
# anti-spam policy (advisory alerts keep their long floor).
SEVERITY_CRITICAL = "critical"
SEVERITY_HIGH = "high"
SEVERITY_ADVISORY = "advisory"
PRIORITY_TIERS = {SEVERITY_CRITICAL: 3, SEVERITY_HIGH: 2, SEVERITY_ADVISORY: 1}

# Advisory alerts deliberately keep their long anti-spam floor.
ADVISORY_EVENT_TYPES = frozenset({"inference.kv_cache_miss", "memory.high"})

# Brief cold prefills are acceptable; cache-loss diagnostics need observed latency.
KV_MISS_MIN_FIRST_OUTPUT_SECONDS = 300.0

# A persistent identity (coin) at or above either threshold is high-priority:
# an outage affecting it is elevated to critical.
CRITICAL_IDENTITY_WEIGHT = 500.0
CRITICAL_IDENTITY_PRIORITY = 500
DEFAULT_IDENTITY_WEIGHT = 1000.0

# Losing one of these services is a core outage regardless of any identity map.
CORE_SERVICE_TARGETS = frozenset({"cointos", "cointos-scheduler", "halogen", "local-inference"})
_LOCAL_INFERENCE_TARGETS = ("halogen", "local-inference")


def _health_url_from_backend_url(url: str) -> str | None:
    """Derive a local inference `/health` URL from a scheduler backend base URL."""
    raw = str(url or "").strip()
    if not raw:
        return None
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/")
    if path.endswith("/health"):
        health_path = path
    elif path.endswith("/v1"):
        health_path = f"{path[:-3]}/health"
    else:
        health_path = f"{path}/health"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, health_path, "", ""))


def resolve_local_inference_probe(
    scheduler_config: Path | None = None,
    cointos_config: Path | None = None,
    fallback_url: str | None = None,
) -> tuple[str, str, tuple[str, ...], bool]:
    """Resolve active local inference probe `(target, health_url, proc_substrs, is_halogen)`.

    Follows the live scheduler backend configuration so switching local engines
    (for example Halogen on :8731 <-> llama-server on :8732) updates health and
    D-state monitoring automatically without stale false-outage storms.
    """
    env_inf_url = os.environ.get("COINTOS_INFERENCE_URL", "").strip()
    if env_inf_url:
        return ("local-inference", env_inf_url, ("llama-server", "flash_serve", "gufo"), False)
    env_hal_url = os.environ.get("COINTOS_HALOGEN_URL", "").strip()
    if env_hal_url:
        return ("halogen", env_hal_url, ("flash_serve", "llama-server"), True)

    sched_path = scheduler_config if scheduler_config is not None else DEFAULT_SCHEDULER_CONFIG
    cointos_path = cointos_config if cointos_config is not None else DEFAULT_COINTOS_CONFIG
    sched_cfg = _load_sidecar_config(sched_path)
    cointos_cfg = _load_sidecar_config(cointos_path)
    backends = sched_cfg.get("backends")
    if isinstance(backends, dict):
        preferred = (
            cointos_cfg.get("default_local_backend")
            or sched_cfg.get("default_backend")
            or "local"
        )
        backend = backends.get(str(preferred))
        if not isinstance(backend, dict) or backend.get("location") != "local":
            fallback_backend = backends.get("local")
            backend = fallback_backend if isinstance(fallback_backend, dict) and fallback_backend.get("location") == "local" else None
        if isinstance(backend, dict) and isinstance(backend.get("url"), str):
            health_url = _health_url_from_backend_url(backend["url"])
            if health_url:
                is_halogen = (
                    backend.get("adapter") == "cointos_scheduler.control_socket"
                    or backend.get("mode") == "step"
                    or "halogen" in str(backend.get("model") or "").lower()
                )
                if is_halogen:
                    return ("halogen", health_url, ("flash_serve",), True)
                return ("local-inference", health_url, ("llama-server", "flash_serve", "gufo"), False)

    url = fallback_url if fallback_url is not None else DEFAULT_HALOGEN_URL
    return ("halogen", url, ("flash_serve", "llama-server"), True)
CORE_OUTAGE_EVENT_TYPES = frozenset({
    "service.unresponsive",
    "service.wedged",
    "service.down",
    "service.crashed",
    "service.failed",
})

# Sustained push-loop lag detection.
PUSH_LAG_EVENT_TYPE = "pipeline.push_lag"
PUSH_LAG_MAX_BEHIND = 5
PUSH_LAG_SUSTAINED_SECONDS = 60.0
PUSH_LAG_EXHAUSTED_SUSTAINED_SECONDS = 30.0

# A critical diagnostic that dies immediately must not respawn in a tight loop.
CRITICAL_CRASH_FLOOR_SECONDS = 30.0
# One terminal native failure publishes several lifecycle facts seconds apart
# (native.error, inference.failed, context.exhausted). Alert once per
# instance+reason inside this window instead of spawning per fact.
RUNTIME_FAILURE_SUPPRESS_SECONDS = 60.0
NON_RETRYABLE_ERROR_THRESHOLD = 1
RETRYABLE_LOOP_ALERT_THRESHOLD = 5
# Halogen needs about a minute to pin weights and bind its HTTP listener after a
# cold start (for example on host boot); workers calling inference during that
# window record retryable transport errors and resume by themselves. Bound the
# startup collateral so a genuinely stuck retry loop still alerts promptly.
INFERENCE_COLD_START_GRACE_SECONDS = 180.0

# Mirror of cointos_scheduler.lifecycle_push.LIFECYCLE_KINDS. Kept local so the
# sidecar stays deployable without importing the scheduler package.
LIFECYCLE_KINDS = frozenset({
    "native.turn.complete",
    "native.error", "inference.error", "inference.failed", "inference.stalled", "inference.stall_abort",
    "request.failed", "instance.configuration_error", "instance.configuration_refresh",
    "instance.configuration_restored",
    "credential.renewal_needed", "credential.retry",
    "request.accepted",
    "request.running",
    "request.complete",
    "request.interrupted",
    "request.cancelled",
    "request.exhausted",
    "instance.pause",
    "instance.resume",
    "instance.stop",
    "instance.delete",
    "instance.complete",
    "instance.wait",
    "instance.configuration",
    "instance.backend",
    "backend.fallback",
    "session.rotated",
    "daemon.failed", "daemon.crash_loop",
    "daemon.died",
    "daemon.ready",
    "context.exhausted",
})

RUNTIME_ERROR_KINDS = frozenset({
    "native.error", "inference.error", "inference.failed", "inference.stalled", "inference.stall_abort",
    "request.failed", "request.interrupted",
    "daemon.failed", "daemon.crash_loop", "daemon.died",
    "instance.configuration_error", "credential.renewal_needed", "credential.retry",
    "context.exhausted",
})
RETRYABLE_LOOP_KINDS = frozenset({"inference.error", "request.interrupted", "daemon.failed", "credential.retry"})

JOURNAL_RULES: list[tuple[str, str, str, re.Pattern[str]]] = [
    (
        # Match Halogen container deaths by container name (e.g.
        # agent-inference-halogen), not by image reference alone, so ephemeral
        # one-shot helper containers such as engine.py's `podman run --rm
        # --entrypoint cat <image> /halogen/tools/serve_api.py` (random names
        # like thirsty_diffie) do not trigger false container-death alerts.
        "inference.model_reloaded",
        "halogen",
        "critical",
        re.compile(
            r"(container died .*\bname=[^,\s)]*halogen"
            r"|^halogen: stop requested"
            r"|^halogen: engine listening after"
            r"|^checkpoint: pinned )",
            re.IGNORECASE,
        ),
    ),
    (
        "inference.compaction_storm",
        "halogen",
        "high",
        re.compile(
            r"(^halogen: .*(?:compacting host memory|compact_stall \+[0-9]{2,})"
            r"|^flash_serve: .*(?:compacting host memory|compact_stall \+[0-9]{2,})"
            r"|^Out of memory: Killed process"
            r"|^oom[-_]kill"
            r"|^cointos watchdog: RSS)",
            re.IGNORECASE,
        ),
    ),
    (
        # PING silence with no compaction evidence is an engine wedge (for
        # example a HIP launch failure that leaves the process spinning), not
        # a host-memory compaction stall. Keep it a distinct alert so triage
        # inspects the GPU rather than waiting for compaction to finish.
        "inference.engine_wedge",
        "halogen",
        "high",
        re.compile(
            r"^halogen: the engine has not answered PING"
            r"(?!.*(?:compacting host memory|compact_stall))",
            re.IGNORECASE,
        ),
    ),
    (
        "inference.context_refusal",
        "halogen",
        "high",
        re.compile(r"^(?:halogen: |serve_api: )?refused: prompt longer than the context", re.IGNORECASE),
    ),
]


_JOURNAL_SELF_IGNORE_RE = re.compile(
    r"(cointos-health-sidecar:|cointos-health-diag-|CointOS Health Sidecar alert)"
)


def _journal_message(line: str) -> str:
    """Return the log message from a ``journalctl -o short`` line.

    The prefix is the timestamp, host and syslog identifier (optionally with a
    PID), and the message starts after the first ``": "``. Engine rules anchor
    on the start of that message: a one-shot ``podman run --rm --entrypoint
    cat`` helper (random container names such as ``intelligent_fermi``) dumps
    the image's shell entrypoint into the journal, and its indented source
    lines such as ``echo "halogen: engine listening after ${t}s"`` must not
    look like a real engine lifecycle event.
    """
    _, separator, message = line.partition(": ")
    return message if separator else line


def match_journal_line(line: str) -> tuple[str, str, str] | None:
    """Return (event_type, target, severity) for a journal line, ignoring sidecar self-echoes."""
    if _JOURNAL_SELF_IGNORE_RE.search(line):
        return None
    message = _journal_message(line)
    for ev_type, target, severity, pattern in JOURNAL_RULES:
        if pattern.search(message):
            return (ev_type, target, severity)
    return None


def _handle_signal(signum: int, _frame: object) -> None:
    LOG.info("Received signal %s; stopping.", signum)
    STOP_EVENT.set()


def _read_token(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def send_telegram(text: str, env_file: Path | None = None, chat_id: int | None = None, bot: str = DEFAULT_BOT, sender: str | None = "health-sidecar") -> dict:
    # Prefer the standalone cointos-messenger daemon when available.
    tok = _read_token(DEFAULT_MESSENGER_TOKEN_FILE) or _read_token(DEFAULT_EVENTS_TOKEN_FILE)
    if tok:
        try:
            body: dict = {"bot": bot, "text": text[:4000]}
            if sender:
                body["sender"] = sender
            if chat_id is not None:
                body["chat_id"] = chat_id
            req = urllib.request.Request(
                f"{DEFAULT_MESSENGER_URL.rstrip('/')}/send",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            LOG.debug("cointos-messenger unavailable (%s); falling back to direct Telegram API.", exc)

    from . import messenger as _messenger
    mcfg = _messenger.load_config()
    bot_envs = _messenger.resolve_bot_envs(mcfg)
    resolved_env = env_file or bot_envs.get(bot) or bot_envs.get("default")
    resolved_chat = chat_id if chat_id is not None else mcfg.get("default_chat_id")
    if not resolved_env or resolved_chat is None:
        raise RuntimeError("No messenger daemon or Telegram fallback configured in ~/.config/cointos/messenger.json")
    bot_token = _messenger.load_bot_token(bot, {bot: resolved_env, "default": resolved_env})
    final_text = f"[{sender}] {text}" if sender and not text.lstrip().startswith(f"[{sender}]") else text
    receipts = _messenger.telegram_send_chunks(bot_token, int(resolved_chat), final_text[:4000])
    return receipts[-1] if receipts else {"ok": True}


def parse_psi_some_total(psi_txt: str) -> int | None:
    """Return the cumulative 'some' stall total in microseconds from /proc/pressure/memory text."""
    for line in psi_txt.splitlines():
        parts = line.split()
        if parts and parts[0] == "some":
            for tok in parts[1:]:
                if tok.startswith("total="):
                    try:
                        return int(tok.split("=", 1)[1])
                    except ValueError:
                        return None
    return None


def check_psi_stall_delta(
    prev_total: int | None,
    psi_txt: str,
    *,
    threshold_us: int = PSI_STALL_THRESHOLD_US,
) -> tuple[bool, int | None, int | None]:
    """Verify a PSI POLLPRI wakeup reflects >= threshold_us actual stall growth.

    Linux kernel PSI triggers initialize their first window with start_value=0, so the
    very first microsecond of stall after trigger registration can fire a spurious POLLPRI
    against the cumulative boot-time total. Comparing against prev_total filters that out.
    """
    cur_total = parse_psi_some_total(psi_txt)
    if cur_total is None:
        return True, prev_total, None
    if prev_total is None:
        return True, cur_total, None
    delta_us = cur_total - prev_total
    return delta_us >= threshold_us, cur_total, delta_us


def read_pressure_vmstat(path: Path = Path("/proc/vmstat")) -> dict[str, int]:
    """Read only fixed kernel counters; do not scan files or process contents."""
    out: dict[str, int] = {}
    try:
        text = path.read_text(encoding="ascii")
    except OSError:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[0] not in PRESSURE_VMSTAT_KEYS:
            continue
        try:
            value = int(parts[1])
        except ValueError:
            continue
        if value >= 0:
            out[parts[0]] = value
    return out


def pressure_vmstat_evidence(
    before: dict[str, int], after: dict[str, int], elapsed: float,
) -> dict:
    """Keep units and interval explicit; missing/reset counters are not zero deltas."""
    return {
        "vmstat": after,
        "vmstat_delta": {
            key: value - before[key]
            for key, value in after.items()
            if key in before and value >= before[key]
        },
        "vmstat_interval_seconds": round(max(0.0, elapsed), 6),
        "page_size_bytes": os.sysconf("SC_PAGE_SIZE"),
    }


def read_pressure_zones(
    path: Path = Path("/proc/zoneinfo"), *, max_bytes: int = 262144,
    limit: int = 64,
) -> dict:
    """Bounded zone gauges only; snapshots cannot establish the reclaim actor."""
    result = {
        "captured_at": time.time(), "page_size_bytes": os.sysconf("SC_PAGE_SIZE"),
        "zones": [], "partial": False, "unavailable": False, "truncated": False,
    }
    if max_bytes <= 0 or limit <= 0:
        result.update(partial=True, truncated=True)
        return result
    try:
        with path.open("rb") as stream:
            data = stream.read(max_bytes + 1)
    except OSError:
        result.update(partial=True, unavailable=True)
        return result
    if len(data) > max_bytes:
        result.update(partial=True, truncated=True)
        # Never interpret the final incomplete line as a valid gauge.
        data = data[:max_bytes].rsplit(b"\n", 1)[0] if b"\n" in data[:max_bytes] else b""
    current = None
    keys = {"min", "low", "high", "boost", "managed", "present", "spanned"}
    for line in data.decode("ascii", errors="replace").splitlines():
        header = re.fullmatch(r"Node\s+(\d+),\s+zone\s+([A-Za-z0-9_]+)\s*", line)
        if header:
            if len(result["zones"]) >= limit:
                result.update(partial=True, truncated=True)
                break
            current = {"node": int(header[1]), "zone": header[2]}
            result["zones"].append(current)
            continue
        if line.startswith("Node"):
            current = None
            result["partial"] = True
        if current is None:
            continue
        parts = line.split()
        if parts[:2] == ["pages", "free"]:
            parts = ["free"] + parts[2:]
        if parts and parts[0] in keys | {"free"}:
            if len(parts) == 2 and parts[1].isascii() and parts[1].isdigit():
                current[parts[0]] = int(parts[1])
            else:
                result["partial"] = True
    if not result["zones"] or any(
        not {"free", "min", "low", "high", "boost", "managed"} <= zone.keys()
        for zone in result["zones"]
    ):
        result["partial"] = True
    return result


def read_pressure_buddyinfo(
    path: Path = Path("/proc/buddyinfo"), *, max_bytes: int = 65536,
    limit: int = 64,
) -> dict:
    """Bounded per-zone buddy free-block counts by order (2^order pages)."""
    result = {
        "captured_at": time.time(), "page_size_bytes": os.sysconf("SC_PAGE_SIZE"),
        "zones": [], "partial": False, "unavailable": False, "truncated": False,
    }
    if max_bytes <= 0 or limit <= 0:
        result.update(partial=True, truncated=True)
        return result
    try:
        with path.open("rb") as stream:
            data = stream.read(max_bytes + 1)
    except OSError:
        result.update(partial=True, unavailable=True)
        return result
    if len(data) > max_bytes:
        result.update(partial=True, truncated=True)
        # Never interpret the final incomplete line as a valid buddy count list.
        data = data[:max_bytes].rsplit(b"\n", 1)[0] if b"\n" in data[:max_bytes] else b""
    for line in data.decode("ascii", errors="replace").splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"Node\s+(\d+),\s+zone\s+([A-Za-z0-9_]+)\s+(.+)", line.strip())
        if not match:
            result["partial"] = True
            continue
        if len(result["zones"]) >= limit:
            result.update(partial=True, truncated=True)
            break
        tokens = match[3].split()
        if not tokens or any(not (tok.isascii() and tok.isdigit()) for tok in tokens):
            result["partial"] = True
            continue
        result["zones"].append({
            "node": int(match[1]),
            "zone": match[2],
            "orders": [int(tok) for tok in tokens],
        })
    if not result["zones"]:
        result["partial"] = True
    return result


def read_process_io(
    proc: Path = Path("/proc"), *, limit: int = 4096,
    cgroup_root: Path = Path("/sys/fs/cgroup"), cgroup_limit: int = 64,
) -> dict:
    """Bounded kernel metadata only: never read argv, environment, cwd or files."""
    samples = {}
    examined = 0
    skipped = 0
    io_skipped = 0
    cgroup_skipped = 0
    cgroups = {}
    group_paths = set()
    truncated = False
    try:
        with os.scandir(proc) as entries:
            for entry in entries:
                if not entry.name.isdecimal():
                    continue
                if examined >= limit:
                    truncated = True
                    break
                examined += 1
                try:
                    base = proc / entry.name
                    # starttime distinguishes PID reuse; comm may contain spaces
                    # or parentheses, so split after the final closing parenthesis.
                    stat = (base / "stat").read_text(encoding="utf-8")
                    end = stat.rindex(")")
                    fields = stat[end + 2:].split()
                    start = int(fields[19])
                    ppid = int(fields[1])
                    major_faults = int(fields[9])
                    if min(start, ppid, major_faults) < 0:
                        raise ValueError("negative process counter")
                    samples[int(entry.name)] = {
                        "start_ticks": start, "ppid": ppid,
                        "comm": stat[stat.index("(") + 1:end][:64],
                        "major_faults": major_faults,
                    }
                except (OSError, ValueError, IndexError, KeyError):
                    # Exits and permission-denied processes are normal.
                    skipped += 1
                    continue
                sample = samples[int(entry.name)]
                try:
                    counters = dict(line.split(":", 1) for line in
                                    (base / "io").read_text(encoding="ascii").splitlines())
                    parsed_io = {}
                    for io_key in ("read_bytes", "write_bytes"):
                        if io_key in counters:
                            value = int(counters[io_key])
                            if value < 0:
                                raise ValueError("negative I/O counter")
                            parsed_io[io_key] = value
                    if not parsed_io:
                        raise KeyError("read_bytes")
                    sample.update(parsed_io)
                except (OSError, ValueError, KeyError):
                    # Kernel workers and other UIDs can expose stat but deny io.
                    io_skipped += 1
                try:
                    unified = next(line[3:] for line in
                                   (base / "cgroup").read_text(encoding="ascii").splitlines()
                                   if line.startswith("0::"))
                    if (not unified.startswith("/") or len(unified) > 1024
                            or any(part in {".", ".."} for part in unified.split("/"))):
                        raise ValueError("invalid cgroup path")
                    sample["cgroup"] = unified
                    group_paths.add(unified)
                except (OSError, ValueError, StopIteration):
                    cgroup_skipped += 1
    except OSError:
        return {"samples": {}, "examined": examined, "unavailable": True}
    # Prioritize real container and diagnostic groups over unrelated early PIDs.
    # An independent metadata budget bounds reads without walking the cgroup tree.
    def priority(group: str) -> tuple[int, str]:
        rank = (0 if "libpod-" in group or "cointos-inference" in group else
                1 if "cointos-health-diag-" in group else
                2 if "cointos" in group else 3)
        return rank, group

    selected = sorted(group_paths, key=priority)[:max(0, cgroup_limit)]
    cgroup_skipped += len(group_paths) - len(selected)
    for group in selected:
        cgroups[group] = read_cgroup_pressure(cgroup_root / group.lstrip("/"))
        if not {"some_total_us", "full_total_us", "high",
                "max", "oom", "oom_kill"} <= cgroups[group].keys():
            cgroup_skipped += 1
    return {"samples": samples, "examined": examined, "skipped": skipped,
            "io_skipped": io_skipped, "cgroup_skipped": cgroup_skipped,
            "cgroups": cgroups, "truncated": truncated}


def read_cgroup_pressure(base: Path) -> dict[str, int]:
    """Read only fixed, content-free unified-cgroup memory counters."""
    counters = {}
    try:
        counters["_inode"] = base.stat().st_ino
    except OSError:
        return counters
    try:
        for line in (base / "memory.pressure").read_text(encoding="ascii").splitlines():
            fields = line.split()
            if fields and fields[0] in {"some", "full"}:
                total = next(int(field[6:]) for field in fields[1:]
                             if field.startswith("total="))
                if total >= 0:
                    counters[fields[0] + "_total_us"] = total
    except (OSError, ValueError, StopIteration):
        pass
    try:
        for line in (base / "memory.events").read_text(encoding="ascii").splitlines():
            key, value = line.split()
            if key in {"high", "max", "oom", "oom_kill"} and int(value) >= 0:
                counters[key] = int(value)
    except (OSError, ValueError):
        pass
    try:
        for line in (base / "memory.stat").read_text(encoding="ascii").splitlines():
            key, value = line.split()
            if key in {"workingset_refault_file", "workingset_restore_file",
                       "pgscan", "pgsteal", "pgmajfault"} and int(value) >= 0:
                counters[key] = int(value)
    except (OSError, ValueError):
        pass
    return counters


def process_io_evidence(before: dict, after: dict, elapsed: float) -> dict:
    """Rank I/O and faults independently; unavailable counters never imply zero."""
    readers = []
    writers = []
    faulters = []
    groups = []
    if elapsed > 0:
        for pid, current in after.get("samples", {}).items():
            previous = before.get("samples", {}).get(pid)
            if previous is None or previous["start_ticks"] != current["start_ticks"]:
                continue
            identity = {
                "pid": pid, "ppid": current["ppid"], "comm": current["comm"],
                "start_ticks": current["start_ticks"],
            }
            if "cgroup" in current:
                identity["cgroup"] = current["cgroup"]
            for key, ranked, delta_key, rate_key in (
                ("read_bytes", readers, "read_bytes_delta", "read_bytes_per_second"),
                ("write_bytes", writers, "write_bytes_delta", "write_bytes_per_second"),
                ("major_faults", faulters, "major_faults_delta", "major_faults_per_second"),
            ):
                if key in current and key in previous:
                    delta = current[key] - previous[key]
                    if delta > 0:
                        ranked.append({
                            **identity, delta_key: delta,
                            rate_key: round(delta / elapsed),
                        })
        for group, current in after.get("cgroups", {}).items():
            previous = before.get("cgroups", {}).get(group, {})
            if current.get("_inode") != previous.get("_inode"):
                continue
            delta = {key: value - previous[key] for key, value in current.items()
                     if key != "_inode" and key in previous and value >= previous[key]}
            if any(delta.values()):
                groups.append({"cgroup": group, "delta": delta})
    readers.sort(key=lambda item: item["read_bytes_delta"], reverse=True)
    writers.sort(key=lambda item: item["write_bytes_delta"], reverse=True)
    faulters.sort(key=lambda item: item["major_faults_delta"], reverse=True)
    groups.sort(key=lambda item: item["delta"].get("full_total_us", 0), reverse=True)
    return {
        "process_io": {
            "interval_seconds": round(max(0.0, elapsed), 6),
            "top_readers": readers[:5],
            "top_writers": writers[:5],
            "top_major_faulters": faulters[:5],
            "cgroup_deltas": groups[:5],
            "examined_before": before.get("examined", 0),
            "examined_after": after.get("examined", 0),
            "io_unavailable_before": before.get("io_skipped", 0),
            "io_unavailable_after": after.get("io_skipped", 0),
            "cgroups_examined_before": len(before.get("cgroups", {})),
            "cgroups_examined_after": len(after.get("cgroups", {})),
            "cgroups_unavailable_or_capped_before": before.get("cgroup_skipped", 0),
            "cgroups_unavailable_or_capped_after": after.get("cgroup_skipped", 0),
            "partial": any(snapshot.get("truncated") or snapshot.get("unavailable")
                           or snapshot.get("skipped") or snapshot.get("io_skipped")
                           or snapshot.get("cgroup_skipped")
                           for snapshot in (before, after)),
        },
    }


def read_disk_usage(path: str = "/") -> dict[str, float] | None:
    """Return free/total GiB and used percent for the filesystem holding ``path``."""
    try:
        vfs = os.statvfs(path)
    except OSError:
        return None
    total = vfs.f_blocks * vfs.f_frsize
    free = vfs.f_bavail * vfs.f_frsize
    if total <= 0:
        return None
    return {
        "path": path,
        "total_gib": total / (1024 ** 3),
        "free_gib": free / (1024 ** 3),
        "used_pct": (total - free) / total * 100.0,
    }


def read_meminfo(path: Path = Path("/proc/meminfo")) -> dict[str, int]:
    """Return selected /proc/meminfo gauges in KiB."""
    wanted = {
        "MemTotal", "MemFree", "MemAvailable", "Cached",
        "AnonPages", "SwapTotal", "SwapFree", "GPUActive",
    }
    out: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].rstrip(":") in wanted:
                out[parts[0].rstrip(":")] = int(parts[1])
    except (OSError, ValueError):
        pass
    return out


def _meminfo_summary_gib(mem: dict[str, int]) -> dict[str, float]:
    """Convert selected KiB meminfo gauges into bounded GiB figures."""
    summary: dict[str, float] = {}
    for key, field in (
        ("MemAvailable", "mem_available_gib"),
        ("MemFree", "mem_free_gib"),
        ("AnonPages", "anon_pages_gib"),
        ("Cached", "cached_gib"),
        ("GPUActive", "gpu_active_gib"),
    ):
        if key in mem:
            summary[field] = round(mem[key] / (1024 * 1024), 2)
    if "SwapTotal" in mem and "SwapFree" in mem:
        summary["swap_used_gib"] = round(
            max(0, mem["SwapTotal"] - mem["SwapFree"]) / (1024 * 1024), 2,
        )
    return summary


def read_halogen_kfd_snapshot(
    proc: Path = Path("/proc"),
    kfd_proc: Path = Path("/sys/class/kfd/kfd/proc"),
    *,
    limit: int = 4096,
    max_comms: int = 5,
    max_engines: int = 4,
    max_kfd_stats: int = 8,
) -> dict:
    """Capture bounded comm-aggregated RSS and Halogen/KFD eviction state.

    Reads only fixed kernel metadata (/proc/<pid>/stat, /proc/<pid>/status for
    flash_serve, and /sys/class/kfd/kfd/proc/<pid>/stats_*/evicted_ms). Never
    reads argv, environment, cwd, maps, or user files.
    """
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        page_size = 4096
    comm_totals: dict[str, list[int]] = {}  # comm -> [count, rss_bytes]
    engine_pids: list[int] = []
    examined = 0
    skipped = 0
    truncated = False
    try:
        with os.scandir(proc) as entries:
            for entry in entries:
                if not entry.name.isdecimal():
                    continue
                if examined >= limit:
                    truncated = True
                    break
                examined += 1
                pid = int(entry.name)
                try:
                    stat = (proc / entry.name / "stat").read_text(encoding="utf-8")
                    lparen = stat.index("(")
                    rparen = stat.rindex(")")
                    comm = stat[lparen + 1:rparen][:64]
                    fields = stat[rparen + 2:].split()
                    rss_pages = int(fields[21]) if len(fields) > 21 else 0
                    if rss_pages < 0:
                        raise ValueError("negative rss")
                except (OSError, ValueError, IndexError):
                    skipped += 1
                    continue
                if comm in ("flash_serve", "llama-server", "gufo") and len(engine_pids) < max_engines:
                    engine_pids.append(pid)
                if comm and rss_pages > 0:
                    bucket = comm_totals.get(comm)
                    rss_bytes = rss_pages * page_size
                    if bucket is None:
                        comm_totals[comm] = [1, rss_bytes]
                    else:
                        bucket[0] += 1
                        bucket[1] += rss_bytes
    except OSError:
        return {"halogen": [], "top_rss_comms": [], "examined": 0, "unavailable": True}

    halogen: list[dict] = []
    for pid in engine_pids:
        row: dict[str, Any] = {"pid": pid}
        try:
            for line in (proc / str(pid) / "status").read_text(encoding="utf-8").splitlines():
                if line.startswith("State:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        row["state"] = parts[1]
                else:
                    for prefix, out_key in (
                        ("VmRSS:", "rss_gib"),
                        ("RssFile:", "rss_file_gib"),
                        ("RssAnon:", "rss_anon_gib"),
                        ("VmSwap:", "swap_gib"),
                    ):
                        if line.startswith(prefix):
                            parts = line.split()
                            if len(parts) >= 2:
                                val = int(parts[1])
                                if val >= 0:
                                    row[out_key] = round(val / (1024 * 1024), 2)
        except (OSError, ValueError):
            pass
        kfd_dir = kfd_proc / str(pid)
        try:
            evicted_total = 0
            found_kfd = False
            with os.scandir(kfd_dir) as kentries:
                checked = 0
                for kentry in kentries:
                    if not kentry.name.startswith("stats_"):
                        continue
                    if checked >= max_kfd_stats:
                        break
                    checked += 1
                    try:
                        val = int((kfd_dir / kentry.name / "evicted_ms").read_text(encoding="ascii").strip())
                        if val >= 0:
                            evicted_total += val
                            found_kfd = True
                    except (OSError, ValueError):
                        continue
            if found_kfd:
                row["kfd_evicted_ms"] = evicted_total
        except OSError:
            pass
        halogen.append(row)

    ranked = sorted(
        (
            {"comm": comm, "count": count, "rss_gib": round(rss_bytes / (1024 ** 3), 2)}
            for comm, (count, rss_bytes) in comm_totals.items()
        ),
        key=lambda item: item["rss_gib"],
        reverse=True,
    )[:max(0, max_comms)]
    return {
        "halogen": halogen,
        "top_rss_comms": ranked,
        "examined": examined,
        "skipped": skipped,
        "truncated": truncated,
    }


def probe_halogen_control_info(health_url: str = DEFAULT_HALOGEN_URL, timeout: float = 2.0) -> dict | None:
    """Query Halogen's non-serialized /control info endpoint for active op metadata."""
    try:
        base = health_url.rsplit("/health", 1)[0] if health_url.endswith("/health") else health_url.rstrip("/")
        req = urllib.request.Request(
            f"{base}/control",
            data=b'{"op":"info"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read(16384).decode("utf-8", errors="replace"))
        result = payload.get("result")
        if not isinstance(result, dict):
            return None
        out: dict[str, Any] = {}
        if isinstance(result.get("epoch"), str):
            out["epoch"] = result["epoch"][:64]
        if isinstance(result.get("owners"), list):
            out["owner_count"] = len(result["owners"])
        if isinstance(result.get("resident_state_bytes"), int):
            out["resident_state_bytes"] = result["resident_state_bytes"]
        op = result.get("control_operation")
        if isinstance(op, dict):
            out["control_operation"] = {
                k: op[k] for k in ("op", "phase", "age_seconds") if k in op
            }
        else:
            out["control_operation"] = None
        return out
    except Exception:
        return None


_JOURNAL_HALOGEN_EVIDENCE_EVENTS = frozenset({
    "inference.compaction_storm",
    "inference.engine_wedge",
})


def collect_halogen_stall_evidence(
    health_url: str = DEFAULT_HALOGEN_URL,
    *,
    include_control: bool = True,
) -> dict[str, Any]:
    """Collect bounded meminfo, vmstat, KFD/comm-RSS, and optional Halogen control info."""
    evidence: dict[str, Any] = {}
    mem_summary = _meminfo_summary_gib(read_meminfo())
    if mem_summary:
        evidence["meminfo"] = mem_summary
    vm = read_pressure_vmstat()
    if vm:
        vm_subset = {
            k: vm[k]
            for k in ("compact_stall", "workingset_refault_file", "pgmajfault", "pgsteal_kswapd", "oom_kill")
            if k in vm
        }
        if vm_subset:
            evidence["vmstat"] = vm_subset
    evidence["kfd_memory"] = read_halogen_kfd_snapshot()
    if include_control:
        ctrl_info = probe_halogen_control_info(health_url)
        if ctrl_info is not None:
            evidence["control_info"] = ctrl_info
    return evidence


def find_process_rss_mb(match_substr: str) -> list[tuple[int, float, str]]:
    """Return [(pid, rss_mib, comm)] for processes whose cmdline contains match_substr."""
    results: list[tuple[int, float, str]] = []
    page_size = os.sysconf("SC_PAGE_SIZE")
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_text(encoding="utf-8", errors="replace").replace("\0", " ")
            if match_substr not in cmd:
                continue
            statm = (entry / "statm").read_text(encoding="utf-8").split()
            rss_mb = (int(statm[1]) * page_size) / (1024 * 1024)
            comm = (entry / "comm").read_text(encoding="utf-8").strip()
            results.append((int(entry.name), rss_mb, comm))
        except (OSError, IndexError, ValueError):
            continue
    return results


def find_process_state(match_substr: str) -> list[tuple[int, str, str]]:
    """Return [(pid, state_char, comm)] for matching processes (e.g. 'D' = uninterruptible sleep).

    A target containing a space is matched as a command-line substring (for
    example ``cointos-service serve``). A single binary name is matched against
    argv[0]'s basename or ``comm`` exactly, so an engine name such as ``gufo``
    cannot also match an unrelated ``gufo-mtp-trainer`` command line.
    """
    exact_name = " " not in match_substr
    results: list[tuple[int, str, str]] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
            comm = (entry / "comm").read_text(encoding="utf-8").strip()
            if exact_name:
                argv0 = raw_cmd.split(b"\0", 1)[0].decode("utf-8", errors="replace")
                basename = Path(argv0).name if argv0 else ""
                if basename != match_substr and comm != match_substr:
                    continue
            else:
                cmd = raw_cmd.decode("utf-8", errors="replace").replace("\0", " ")
                if match_substr not in cmd:
                    continue
            stat_txt = (entry / "stat").read_text(encoding="utf-8")
            rparen = stat_txt.rfind(")")
            state_char = stat_txt[rparen + 2:rparen + 3] if rparen != -1 else "?"
            results.append((int(entry.name), state_char, comm))
        except (OSError, IndexError, ValueError):
            continue
    return results


def _read_proc_btime_and_clk_tck(proc_root: Path = Path("/proc")) -> tuple[float, float] | None:
    btime: float | None = None
    try:
        for line in (proc_root / "stat").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("btime "):
                btime = float(line.split()[1])
                break
    except (OSError, IndexError, ValueError):
        return None
    if btime is None:
        return None
    try:
        clk_tck = float(os.sysconf("SC_CLK_TCK"))
    except (AttributeError, OSError, ValueError):
        return None
    if clk_tck <= 0:
        return None
    return btime, clk_tck


def _read_proc_start_time(entry: Path, btime: float, clk_tck: float) -> float | None:
    try:
        stat_txt = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_txt.rfind(")")
        if rparen == -1:
            return None
        fields = stat_txt[rparen + 2:].split()
        start_ticks = int(fields[19])
        return btime + (start_ticks / clk_tck)
    except (OSError, IndexError, ValueError):
        return None


def find_process_started_at(
    match_names: tuple[str, ...] | list[str],
    *,
    proc_root: Path = Path("/proc"),
) -> float | None:
    """Return newest wall-clock start timestamp (epoch seconds) for matching engine binaries."""
    targets = {name for name in match_names if name}
    if not targets:
        return None
    clock = _read_proc_btime_and_clk_tck(proc_root)
    if clock is None:
        return None
    btime, clk_tck = clock
    newest: float | None = None
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
            argv0 = raw_cmd.split(b"\0", 1)[0].decode("utf-8", errors="replace")
            basename = Path(argv0).name if argv0 else ""
            comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            if basename not in targets and comm not in targets:
                continue
        except OSError:
            continue
        started_at = _read_proc_start_time(entry, btime, clk_tck)
        if started_at is not None and (newest is None or started_at > newest):
            newest = started_at
    return newest


def find_engine_supervisor_started_at(
    *,
    proc_root: Path = Path("/proc"),
) -> float | None:
    """Return newest start timestamp for a `cointos_scheduler.engine` supervisor."""
    clock = _read_proc_btime_and_clk_tck(proc_root)
    if clock is None:
        return None
    btime, clk_tck = clock
    newest: float | None = None
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [part.decode("utf-8", errors="replace") for part in raw_cmd.split(b"\0") if part]
        if not any(part == "cointos_scheduler.engine" for part in argv[:4]):
            continue
        started_at = _read_proc_start_time(entry, btime, clk_tck)
        if started_at is not None and (newest is None or started_at > newest):
            newest = started_at
    return newest


def inference_engine_cold_starting(
    *,
    now: float | None = None,
    grace_seconds: float = INFERENCE_COLD_START_GRACE_SECONDS,
    timeout: float = 3.0,
    scheduler_config: Path | None = None,
    cointos_config: Path | None = None,
    proc_root: Path = Path("/proc"),
) -> bool:
    """True only while a freshly started local inference engine is still loading.

    Both the supervisor and its engine process must have started within the
    bounded grace window, and the health endpoint must still be failing. Once
    the engine answers, or the grace expires, retryable failures alert as usual.
    """
    now = time.time() if now is None else now
    supervisor = find_engine_supervisor_started_at(proc_root=proc_root)
    if supervisor is None or not (0 <= now - supervisor <= grace_seconds):
        return False
    _, health_url, inf_procs, _ = resolve_local_inference_probe(
        scheduler_config=scheduler_config,
        cointos_config=cointos_config,
        fallback_url=DEFAULT_HALOGEN_URL,
    )
    engine = find_process_started_at(inf_procs, proc_root=proc_root)
    if engine is None or not (0 <= now - engine <= grace_seconds):
        return False
    healthy, _ = probe_http(health_url, timeout=timeout)
    return not healthy


def find_scheduler_started_at(
    runtime_db: Path | None = None,
    *,
    proc_root: Path = Path("/proc"),
) -> float | None:
    """Return newest start timestamp (epoch seconds) for the matching `cointos-scheduler serve` process.

    Falls back to host boot time (`btime`) when no matching scheduler process is running yet
    so a fresh boot does not immediately flag pre-reboot persisted requests before startup completes.
    """
    clock = _read_proc_btime_and_clk_tck(proc_root)
    if clock is None:
        return None
    btime, clk_tck = clock
    target_root = os.path.normpath(str(runtime_db.parent)) if runtime_db is not None else None
    newest: float | None = None
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return btime
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [part.decode("utf-8", errors="replace") for part in raw_cmd.split(b"\0") if part]
        if not argv:
            continue
        matched = any(
            Path(argv[idx]).name == "cointos-scheduler"
            and idx + 1 < len(argv)
            and argv[idx + 1] == "serve"
            for idx in range(min(2, len(argv)))
        )
        if not matched:
            continue
        if target_root is not None:
            proc_root_arg: str | None = None
            for idx, token in enumerate(argv):
                if token == "--root" and idx + 1 < len(argv):
                    proc_root_arg = os.path.normpath(argv[idx + 1])
                    break
                if token.startswith("--root="):
                    proc_root_arg = os.path.normpath(token.split("=", 1)[1])
                    break
            if proc_root_arg is not None and proc_root_arg != target_root:
                continue
        started_at = _read_proc_start_time(entry, btime, clk_tck)
        if started_at is not None and (newest is None or started_at > newest):
            newest = started_at
    return newest if newest is not None else btime


def flex_events_pipeline(events_url: str, token: str | None, timeout: float = 5.0) -> tuple[bool, str]:
    """End-to-end write+read round-trip on subscriberless `system.health.probe` (zero inference)."""
    if not token:
        return True, "no token"
    base = events_url.rstrip("/")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    stage = "POST /streams"
    try:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(f"{base}/streams", data=json.dumps({"id": PROBE_STREAM}).encode("utf-8"), method="POST", headers=headers),
                timeout=timeout,
            ) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 409):
                return False, f"POST /streams HTTP {exc.code}"
        stage = "POST /events"
        probe_id = f"probe_{int(time.time() * 1000)}"
        pub_req = urllib.request.Request(
            f"{base}/events",
            data=json.dumps({"stream": PROBE_STREAM, "type": "health.probe", "id": probe_id, "payload": {"ts": time.time(), "probe_id": probe_id}}).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        with urllib.request.urlopen(pub_req, timeout=timeout) as resp:
            posted = json.loads(resp.read().decode("utf-8"))
        event_id = posted.get("id")
        if not isinstance(event_id, str) or not event_id:
            return False, f"POST /events missing event id for {probe_id}"
        seq = int(posted.get("seq") or 0)
        stage = "GET /events"
        get_req = urllib.request.Request(f"{base}/events?stream={PROBE_STREAM}&after={max(0, seq - 1)}", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(get_req, timeout=timeout) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if any(
            isinstance(it, dict)
            and it.get("id") == event_id
            and (not isinstance(it.get("payload"), dict) or it["payload"].get("probe_id") in (None, probe_id))
            for it in items
        ):
            return True, f"seq={seq}"
        return False, f"published {event_id} ({probe_id}) not returned by GET /events"
    except Exception as exc:
        return False, f"{stage}: {exc}"[:200]


INTENTIONALLY_HELD_DELIVERY_ERRORS: tuple[str, ...] = (
    "job is explicitly paused; delivery retained",
    "job is explicitly stopped; delivery retained",
    "identity is inactive; delivery retained",
    "scheduled job is paused; delivery retained",
    "identity hold prevents scheduled job admission",
    "identity hold prevents job revival",
    "explicit child hold prevents revival; delivery retained",
)


def check_stuck_deliveries(events_db: Path) -> list[dict]:
    """Return deliveries currently stuck in pending/admitting/uncertain states (read-only).

    Excludes pending deliveries that are intentionally retained by an explicit
    user/operator hold (stopped job, inactive identity, paused scheduled job).
    """
    if not events_db.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{events_db}?mode=ro", uri=True, timeout=5)
        try:
            placeholders = ",".join("?" for _ in INTENTIONALLY_HELD_DELIVERY_ERRORS)
            rows = conn.execute(
                f"SELECT id, event, target, status, error FROM deliveries "
                f"WHERE status IN ('pending','admitting','uncertain') "
                f"AND NOT (status = 'pending' AND COALESCE(error, '') IN ({placeholders})) "
                f"LIMIT 50",
                INTENTIONALLY_HELD_DELIVERY_ERRORS,
            ).fetchall()
            return [{"id": r[0], "event": r[1], "target": r[2], "status": r[3], "error": r[4]} for r in rows]
        finally:
            conn.close()
    except Exception:
        return []


def _open_tool_call(
    conn: sqlite3.Connection,
    instance: str,
    *,
    since: float,
    until: float | None = None,
) -> tuple[float, float | None] | None:
    """Return `(started_at, timeout_seconds)` for a tool call still running for `instance`.

    The native harness emits `session.tool.called` when a tool starts and
    `session.tool.success`/`session.tool.failed` when that call ends. A shell
    call that waits on a benchmark (`sleep 330` with a declared 400 s timeout)
    emits nothing between those events, so the request looks silent although
    the worker is doing exactly the work it was asked to do. An open call is
    active work only up to the timeout the caller declared; the harness ends
    the call at that bound, so a genuinely wedged tool still alerts afterwards.

    `until` bounds the evidence to the instant the probe decided to evaluate.
    A slow probe captures `now` and then scans for many seconds; without the
    upper bound it can read calls that started and finished after `now`,
    conclude the still-open benchmark call had returned, and flag live work.
    """
    pending: dict[str, tuple[float, float | None]] = {}
    # Unary + on +at keeps SQLite on events_owner_kind_seq(owner, kind, seq)
    # instead of events_kind_at plus a TEMP B-TREE sort of all owners' output.
    query = (
        "SELECT at, json_extract(body, '$.output.type'), "
        "json_extract(body, '$.output.data.id'), "
        "json_extract(body, '$.output.data.input.timeout') "
        "FROM events WHERE owner=? AND kind='output' AND +at>=? "
    )
    params: list[object] = [instance, since]
    if until is not None:
        query += "AND +at<=? "
        params.append(until)
    query += "ORDER BY seq DESC LIMIT 4000"
    try:
        rows = conn.execute(query, params).fetchall()
    except sqlite3.OperationalError:
        return None
    rows.reverse()
    for at, event_type, call_id, timeout in rows:
        if not isinstance(at, (int, float)) or not isinstance(call_id, str):
            continue
        if event_type == 'session.tool.called':
            seconds = float(timeout) / 1000.0 if isinstance(timeout, (int, float)) and timeout > 0 else None
            pending[call_id] = (float(at), seconds)
        elif event_type in ('session.tool.success', 'session.tool.failed'):
            pending.pop(call_id, None)
    if not pending:
        return None
    return max(pending.values(), key=lambda item: item[0])


def _recent_inference_chunks_by_instance(
    conn: sqlite3.Connection, *, cutoff: float, until: float | None = None
) -> dict[str, float]:
    """Return latest `chunk` event timestamp per instance for chunks at or after `cutoff`.

    In `cointos_scheduler`, `chunk` events are emitted with `owner = inference_id`
    (not `owner = instance_id`). Scanning `events_kind(kind, seq)` backward until
    `at < cutoff` touches only recent chunks, then resolves each distinct inference
    ID to its instance via primary-key lookup on `records(kind, id)`.
    """
    latest_by_inf: dict[str, float] = {}
    try:
        cur = conn.execute(
            "SELECT owner, at FROM events WHERE kind='chunk' ORDER BY seq DESC"
        )
        for owner, at in cur:
            if not isinstance(at, (int, float)):
                continue
            at_f = float(at)
            if at_f < cutoff - 60.0:
                break
            if until is not None and at_f > until:
                continue
            if at_f < cutoff:
                continue
            if isinstance(owner, str) and owner and owner not in latest_by_inf:
                latest_by_inf[owner] = at_f
    except sqlite3.OperationalError:
        return {}

    latest_by_instance: dict[str, float] = {}
    for inf_id, at_f in latest_by_inf.items():
        try:
            row = conn.execute(
                "SELECT json_extract(body, '$.instance') FROM records "
                "WHERE kind='inference' AND id=?",
                (inf_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            continue
        inst = row[0] if row else None
        if isinstance(inst, str) and inst:
            prev = latest_by_instance.get(inst)
            if prev is None or at_f > prev:
                latest_by_instance[inst] = at_f
    return latest_by_instance


def _recent_completed_metrics_by_instance(
    conn: sqlite3.Connection, *, cutoff: float, until: float | None = None
) -> dict[str, float]:
    """Return latest `recorded_at` per instance for completed inference metrics at or after `cutoff`.

    Instances with `privacy.diagnostics` disabled suppress persisted `output` and
    `chunk` events, while `cointos_scheduler` still records content-free `metrics`
    rows on every finished gateway turn. Only `state == 'complete'` counts as
    progress so failed or uncertain loops still alert.
    """
    latest_by_instance: dict[str, float] = {}
    query = (
        "SELECT json_extract(body, '$.instance'), "
        "MAX(json_extract(body, '$.recorded_at')) "
        "FROM records WHERE kind='metrics' "
        "AND json_valid(body) AND json_type(body) = 'object' "
        "AND json_extract(body, '$.state') = 'complete' "
        "AND json_type(body, '$.instance') = 'text' "
        "AND json_type(body, '$.recorded_at') IN ('integer', 'real') "
        "AND json_extract(body, '$.recorded_at') >= ? "
    )
    params: list[object] = [cutoff]
    if until is not None:
        query += "AND json_extract(body, '$.recorded_at') <= ? "
        params.append(until)
    query += "GROUP BY json_extract(body, '$.instance')"
    try:
        rows = conn.execute(query, params).fetchall()
    except sqlite3.OperationalError:
        return {}
    for inst, recorded_at in rows:
        if isinstance(inst, str) and inst and isinstance(recorded_at, (int, float)):
            latest_by_instance[inst] = float(recorded_at)
    return latest_by_instance


_PARKED_INSTANCE_STATES = frozenset({"paused", "stopped", "deleted", "complete"})


def parked_instances(runtime_db: Path | None, instance_ids: set[str]) -> set[str]:
    """Instance ids explicitly parked by control, where frozen telemetry is expected."""
    if runtime_db is None or not instance_ids or not runtime_db.is_file():
        return set()
    ids = sorted(instance_ids)
    try:
        conn = sqlite3.connect(f"file:{runtime_db}?mode=ro", uri=True, timeout=5)
        try:
            # Project only $.state in SQLite so multi-MiB instance histories never enter Python.
            rows = conn.execute(
                "SELECT id, json_extract(body, '$.state') FROM records "
                "WHERE kind='instances' AND id IN ("
                + ",".join("?" for _ in ids) + ") "
                "AND json_valid(body) AND json_type(body) = 'object'",
                ids,
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return set()
    parked = set()
    for record_id, state in rows:
        if isinstance(state, str) and state in _PARKED_INSTANCE_STATES:
            parked.add(str(record_id))
    return parked


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def fetch_runtime_telemetry(runtime_url: str, runtime_token: str | None, *, timeout: float = 5.0) -> dict | None:
    """Return one live scheduler telemetry payload, or None when unreachable."""
    url = runtime_url.rstrip("/") + "/telemetry"
    headers = {"Authorization": f"Bearer {runtime_token}"} if runtime_token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def telemetry_instance_activity(telemetry: dict | None) -> dict[str, float]:
    """Return each instance's last live step time from scheduler telemetry.

    A native step reports ``updated_at`` while it prefills, decodes or waits on a
    tool call, so a fresh reading is execution progress even when no event row
    exists yet. Only instances holding running or queued work are reported, and
    the value is the timestamp of that work, never a denormalized score.
    """
    activity: dict[str, float] = {}
    instances = telemetry.get("instances") if isinstance(telemetry, dict) else None
    if not isinstance(instances, dict):
        return activity
    for instance, info in instances.items():
        if not isinstance(instance, str) or not instance or not isinstance(info, dict):
            continue
        if not (_is_finite_number(info.get("running")) and float(info["running"]) > 0) and not (
            _is_finite_number(info.get("queued")) and float(info["queued"]) > 0
        ):
            continue
        stamps = [float(value) for value in (info.get("updated_at"), info.get("queued_at")) if _is_finite_number(value)]
        if stamps:
            activity[instance] = max(stamps)
    return activity


def active_request_starts(runtime_db: Path | None, instance_ids: set[str]) -> dict[str, float]:
    """Return the earliest active (queued/running) request timestamp per instance."""
    if runtime_db is None or not instance_ids or not runtime_db.is_file():
        return {}
    ids = sorted(i for i in instance_ids if isinstance(i, str) and i)
    if not ids:
        return {}
    try:
        conn = sqlite3.connect(f"file:{runtime_db}?mode=ro", uri=True, timeout=5)
        try:
            # Project only scalar timestamps in SQLite so large request payloads never enter Python.
            rows = conn.execute(
                "SELECT json_extract(body, '$.instance'), "
                "CASE WHEN json_type(body, '$.started_at') IN ('integer', 'real') THEN json_extract(body, '$.started_at') END, "
                "CASE WHEN json_type(body, '$.admitted_at') IN ('integer', 'real') THEN json_extract(body, '$.admitted_at') END, "
                "CASE WHEN json_type(body, '$.created_at') IN ('integer', 'real') THEN json_extract(body, '$.created_at') END, "
                "CASE WHEN json_type(body, '$.at') IN ('integer', 'real') THEN json_extract(body, '$.at') END "
                "FROM records WHERE kind='requests' "
                "AND json_valid(body) AND json_type(body) = 'object' "
                "AND json_extract(body, '$.state') IN ('queued', 'running') "
                "AND json_extract(body, '$.instance') IN ("
                + ",".join("?" for _ in ids) + ")",
                ids,
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    starts: dict[str, float] = {}
    for inst_id, started_at, admitted_at, created_at, at_val in rows:
        if not isinstance(inst_id, str) or not inst_id:
            continue
        ts = next((float(v) for v in (started_at, admitted_at, created_at, at_val) if _is_finite_number(v)), None)
        if ts is None:
            continue
        prev = starts.get(inst_id)
        if prev is None or ts < prev:
            starts[inst_id] = ts
    return starts


def check_stalled_inference(
    runtime_url: str,
    runtime_token: str | None,
    *,
    stall_seconds: float = 180.0,
    timeout: float = 5.0,
    now: float | None = None,
    runtime_db: Path | None = None,
    last_idle: dict[str, float] | None = None,
    telemetry: dict | None = None,
) -> list[dict]:
    """Return active scheduler instances with running/queued work and no token progress for >= stall_seconds.

    Telemetry does not expose instance state, so a paused instance keeps
    ``running`` set and freezes ``updated_at``. Skip instances that the
    scheduler records as explicitly parked; their silence is intentional.

    When an idle instance wakes up with a newly queued job (``running == 0``
    and ``queued > 0``), ``updated_at`` still holds the previous turn's last
    native step until the new job finishes its first step. Bound the stall
    clock by ``queued_at`` (when present), the last observed idle poll time
    (``last_idle``), and the earliest active request start in ``runtime_db``
    so prior idle time is never mistaken for a queue stall while genuine
    queue stalls still fire at ``stall_seconds``.

    ``telemetry`` accepts a payload the caller already fetched, so one probe
    reads the live runtime once for every detector that needs it.
    """
    ts_now = time.time() if now is None else now
    if telemetry is None:
        telemetry = fetch_runtime_telemetry(runtime_url, runtime_token, timeout=timeout)
        if telemetry is None:
            return []
    instances = telemetry.get("instances")
    if not isinstance(instances, dict):
        return []
    if last_idle is not None:
        for old_id in list(last_idle):
            if old_id not in instances:
                last_idle.pop(old_id, None)
    stalled: list[dict] = []
    activity_by_inst: dict[str, float] = {}
    has_queued_at: set[str] = set()
    for inst_id, info in instances.items():
        if not isinstance(info, dict):
            continue
        running = int(info.get("running") or 0)
        queued = int(info.get("queued") or 0)
        if running <= 0 and queued <= 0:
            if last_idle is not None:
                last_idle[inst_id] = ts_now
            continue
        updated_at = info.get("updated_at")
        queued_at = info.get("queued_at")
        activity_at: float | None = float(updated_at) if _is_finite_number(updated_at) else None
        if _is_finite_number(queued_at):
            has_queued_at.add(inst_id)
            q_ts = float(queued_at)
            activity_at = q_ts if activity_at is None else max(activity_at, q_ts)
        if activity_at is None:
            continue
        if running == 0 and queued > 0 and last_idle is not None:
            idle_at = last_idle.get(inst_id)
            if _is_finite_number(idle_at):
                activity_at = max(activity_at, float(idle_at))
        stale = ts_now - activity_at
        if stale >= stall_seconds:
            activity_by_inst[inst_id] = activity_at
            stalled.append({
                "instance": inst_id,
                "running": running,
                "queued": queued,
                "generated_tokens": info.get("generated_tokens"),
                "stale_seconds": round(stale, 1),
            })
    if stalled:
        parked = parked_instances(runtime_db, {item["instance"] for item in stalled})
        stalled = [item for item in stalled if item["instance"] not in parked]
    queued_only = {
        item["instance"]
        for item in stalled
        if item["running"] == 0 and item["queued"] > 0 and item["instance"] not in has_queued_at
    }
    if queued_only:
        req_starts = active_request_starts(runtime_db, queued_only)
        if req_starts:
            filtered: list[dict] = []
            for item in stalled:
                inst_id = item["instance"]
                req_start = req_starts.get(inst_id) if inst_id in queued_only else None
                if req_start is not None:
                    effective = max(activity_by_inst[inst_id], req_start)
                    stale = ts_now - effective
                    if stale < stall_seconds:
                        continue
                    item = {**item, "stale_seconds": round(stale, 1)}
                filtered.append(item)
            stalled = filtered
    stalled.sort(key=lambda item: item["stale_seconds"], reverse=True)
    return stalled


def engine_busy_for_another_owner(
    runtime_url: str,
    runtime_token: str | None,
    owner: str,
    *,
    timeout: float = 5.0,
) -> bool:
    """True when the local engine is serving a different owner while ``owner`` is not running.

    A request-mode local turn occupies the shared engine slot for its whole
    duration, so a queued owner's silence is queue latency rather than a
    wedged native execution. The worker's ``ProgressWatchdog`` cannot see
    scheduler queueing and reports that silence as ``inference.stalled``.
    Content-free telemetry only: per-instance reading/executing/decoding flags.
    """
    url = runtime_url.rstrip("/") + "/telemetry"
    headers = {"Authorization": f"Bearer {runtime_token}"} if runtime_token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return False
    requests = data.get("requests") if isinstance(data, dict) else None
    if not isinstance(requests, list):
        return False
    owner_queued = False
    owner_active = False
    other_active = False
    for item in requests:
        if not isinstance(item, dict):
            continue
        active = bool(item.get("reading") or item.get("executing") or item.get("decoding"))
        if item.get("instance") == owner:
            if active:
                owner_active = True
            else:
                owner_queued = True
        elif active:
            other_active = True
    # Only a job the local engine knows about and has not started can be waiting
    # in its queue. A hosted backend never appears here, so it is never suppressed.
    return owner_queued and not owner_active and other_active


def check_hanging_requests(
    runtime_db: Path,
    *,
    max_age_seconds: float = 900.0,
    now: float | None = None,
    scheduler_started_at: float | None = None,
    instance_activity: dict[str, float] | None = None,
) -> list[dict]:
    """Return runtime requests stuck in queued/running without progress for >= max_age_seconds (read-only)."""
    if not runtime_db.is_file():
        return []
    ts_now = time.time() if now is None else now
    hanging: list[dict] = []
    recent_inf_chunks: dict[str, float] | None = None
    recent_completed_metrics: dict[str, float] | None = None
    waiting_baselines: dict[str, list] = {}

    def instance_progress_since(instance: str, since: float) -> bool:
        """Whether `instance` produced non-output evidence of progress since `since`."""
        nonlocal recent_inf_chunks, recent_completed_metrics
        # Match the current input and session so a previous turn cannot hide a stall.
        if conn.execute("""
            SELECT 1 FROM records p JOIN records i ON i.kind='instances' AND i.id=p.id
            WHERE p.kind='native_progress' AND p.id=?
              AND json_extract(p.body,'$.session')=json_extract(i.body,'$.session')
              AND json_extract(p.body,'$.request')=json_extract(i.body,'$.active_request')
              AND json_extract(p.body,'$.at') BETWEEN ? AND ?
            UNION ALL
            SELECT 1 FROM records WHERE kind='inference'
              AND json_extract(body,'$.state') IN ('running','paused','uncertain')
              AND json_extract(body,'$.state')='running'
              AND json_extract(body,'$.instance')=?
              AND json_extract(body,'$.progress_at') BETWEEN ? AND ?
            LIMIT 1""", (instance, max(since, ts_now-max_age_seconds), ts_now,
                         instance, max(since, ts_now-max_age_seconds), ts_now)).fetchone():
            return True
        # Check inference-owned `chunk` events (e.g. during compaction or
        # prefill/decode turns that stream chunks before emitting instance output).
        if recent_inf_chunks is None:
            recent_inf_chunks = _recent_inference_chunks_by_instance(
                conn, cutoff=ts_now - max_age_seconds, until=ts_now
            )
        chunk_at = recent_inf_chunks.get(instance)
        if chunk_at is not None and chunk_at >= since and (ts_now - chunk_at) < max_age_seconds:
            return True
        # Check content-free completed inference metrics so private instances
        # with diagnostics disabled still register turn progress.
        if recent_completed_metrics is None:
            recent_completed_metrics = _recent_completed_metrics_by_instance(
                conn, cutoff=ts_now - max_age_seconds, until=ts_now
            )
        metric_at = recent_completed_metrics.get(instance)
        if metric_at is not None and metric_at >= since and (ts_now - metric_at) < max_age_seconds:
            return True
        # A tool call that is still running is worker activity, not a silent
        # request. Honour only the timeout the caller declared, within a bounded
        # scan window, so a wedged tool still alerts.
        open_call = _open_tool_call(
            conn, instance,
            since=ts_now - max_age_seconds - 600.0,
            until=ts_now,
        )
        if open_call is not None:
            call_at, call_timeout = open_call
            if call_timeout is not None and (ts_now - call_at) < call_timeout:
                return True
        return False

    try:
        conn = sqlite3.connect(f"file:{runtime_db}?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute(
                "SELECT id, "
                "CASE WHEN json_type(body, '$.started_at') IN ('integer', 'real') THEN json_extract(body, '$.started_at') END, "
                "CASE WHEN json_type(body, '$.admitted_at') IN ('integer', 'real') THEN json_extract(body, '$.admitted_at') END, "
                "CASE WHEN json_type(body, '$.created_at') IN ('integer', 'real') THEN json_extract(body, '$.created_at') END, "
                "CASE WHEN json_type(body, '$.at') IN ('integer', 'real') THEN json_extract(body, '$.at') END, "
                "json_extract(body, '$.state'), "
                "CASE WHEN json_type(body, '$.instance') = 'text' THEN json_extract(body, '$.instance') END "
                "FROM records WHERE kind='requests' "
                "AND json_valid(body) AND json_type(body) = 'object' "
                "AND json_extract(body, '$.state') IN ('queued', 'running')"
            ).fetchall()
            for req_id, started_at, admitted_at, created_at, at_val, state, instance in rows:
                started = started_at or admitted_at or created_at or at_val
                if not isinstance(started, (int, float)):
                    continue
                started_f = float(started)
                age = ts_now - started_f
                if age < max_age_seconds:
                    continue
                # A request persisted across a host reboot or scheduler restart could
                # not progress while the scheduler was down; allow max_age_seconds
                # after the current scheduler started before flagging it as hanging.
                if isinstance(scheduler_started_at, (int, float)) and not isinstance(scheduler_started_at, bool):
                    sched_start = float(scheduler_started_at)
                    if sched_start <= ts_now + 60.0 and (ts_now - max(started_f, sched_start)) < max_age_seconds:
                        continue
                # A native step in flight reports live progress in scheduler
                # telemetry before it emits any event row: a prefill under a
                # long compaction, a decode slice, or a tool call. An instance
                # that stepped after this request began is executing, so its
                # retained requests are queue latency, not wedges. A frozen
                # reading still alerts at max_age_seconds.
                live_at = instance_activity.get(instance) if instance_activity and isinstance(instance, str) else None
                if _is_finite_number(live_at):
                    live = float(live_at)
                    if live >= started_f and (ts_now - live) < max_age_seconds:
                        continue
                idle_seconds: float | None = None
                if state == "running" and isinstance(instance, str) and instance:
                    if instance not in waiting_baselines:
                        inst_row = conn.execute(
                            "SELECT "
                            "json_type(body, '$.blocking_wait') = 'true', "
                            "json_type(body, '$.awaiting_event') = 'true', "
                            "CASE WHEN json_type(body, '$.wait_after_requests') = 'array' "
                            "THEN json_extract(body, '$.wait_after_requests') END "
                            "FROM records WHERE kind='instances' AND id=? "
                            "AND json_valid(body) AND json_type(body) = 'object'",
                            (instance,),
                        ).fetchone()
                        baseline: list = []
                        if inst_row and inst_row[0] and inst_row[1] and isinstance(inst_row[2], str):
                            try:
                                parsed = json.loads(inst_row[2])
                                if isinstance(parsed, list):
                                    baseline = parsed
                            except ValueError:
                                pass
                        waiting_baselines[instance] = baseline
                    # Only admitted inputs in the armed wait's baseline are
                    # intentionally suspended. New/queued inputs must still alert.
                    if req_id in waiting_baselines[instance]:
                        continue
                    try:
                        # Unary + on +kind forces SQLite to use events_owner(owner, seq)
                        # instead of scanning events_kind across unrelated instances.
                        ev_row = conn.execute(
                            "SELECT at FROM events WHERE owner=? AND +kind IN ('output', 'chunk') "
                            "AND at<=? ORDER BY seq DESC LIMIT 1",
                            (instance, ts_now),
                        ).fetchone()
                    except sqlite3.OperationalError:
                        ev_row = None
                    if ev_row and isinstance(ev_row[0], (int, float)) and float(ev_row[0]) >= started_f:
                        idle = ts_now - float(ev_row[0])
                        if idle < max_age_seconds:
                            continue
                        idle_seconds = round(idle, 1)
                    if instance_progress_since(instance, started_f):
                        continue
                elif state == "queued" and isinstance(instance, str) and instance:
                    # A queued request cannot execute until its instance's earlier
                    # turn finishes. When that sibling is itself running and
                    # producing output/chunks (or has an open tool call), the wait
                    # is queue latency; the sibling's own silence is what would
                    # indicate a wedge. A queued request on an instance with no
                    # active sibling, or behind a silent one, still alerts.
                    sibling = conn.execute(
                        "SELECT CASE "
                        "WHEN json_type(body, '$.started_at') IN ('integer', 'real') "
                        "THEN json_extract(body, '$.started_at') "
                        "WHEN json_type(body, '$.admitted_at') IN ('integer', 'real') "
                        "THEN json_extract(body, '$.admitted_at') "
                        "WHEN json_type(body, '$.created_at') IN ('integer', 'real') "
                        "THEN json_extract(body, '$.created_at') END "
                        "FROM records WHERE kind='requests' AND id<>? "
                        "AND json_valid(body) AND json_type(body) = 'object' "
                        "AND json_extract(body, '$.instance')=? "
                        "AND json_extract(body, '$.state')='running' LIMIT 1",
                        (req_id, instance),
                    ).fetchone()
                    if sibling and isinstance(sibling[0], (int, float)) and not isinstance(sibling[0], bool):
                        sibling_started = float(sibling[0])
                        try:
                            # Unary + on +kind forces SQLite to use events_owner(owner, seq).
                            sib_ev = conn.execute(
                                "SELECT at FROM events WHERE owner=? AND +kind IN ('output', 'chunk') "
                                "AND at<=? ORDER BY seq DESC LIMIT 1",
                                (instance, ts_now),
                            ).fetchone()
                        except sqlite3.OperationalError:
                            sib_ev = None
                        if sib_ev and isinstance(sib_ev[0], (int, float)) and not isinstance(sib_ev[0], bool):
                            sib_at = float(sib_ev[0])
                            if sib_at >= sibling_started and (ts_now - sib_at) < max_age_seconds:
                                continue
                        if instance_progress_since(instance, sibling_started):
                            continue
                entry = {
                    "request_id": req_id,
                    "instance": instance,
                    "state": state,
                    "age_seconds": round(age, 1),
                }
                if idle_seconds is not None:
                    entry["idle_seconds"] = idle_seconds
                hanging.append(entry)
        finally:
            conn.close()
    except Exception:
        return []
    if hanging:
        parked = parked_instances(
            runtime_db,
            {item["instance"] for item in hanging if isinstance(item.get("instance"), str)},
        )
        hanging = [item for item in hanging if item.get("instance") not in parked]
    return hanging


def check_runtime_push_status(events_db: Path) -> tuple[bool, str]:
    """Check whether cointos' runtime SSE push loop is healthy (read-only)."""
    if not events_db.is_file():
        return True, "no db"
    try:
        conn = sqlite3.connect(f"file:{events_db}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT body FROM objects WHERE kind='service_status' AND id='runtime_push'").fetchone()
            if not row:
                return True, "unset"
            data = json.loads(row[0])
            if data.get("ok") is False:
                return False, str(data.get("error") or "runtime_push ok=false")[:200]
            return True, "ok"
        finally:
            conn.close()
    except Exception:
        return True, "unreadable"


def priority_rank(severity: str) -> int:
    """Return the numeric rank of an alert tier (critical > high > advisory)."""
    return PRIORITY_TIERS.get(severity, 0)


def _read_sqlite_rows(path: Path, query: str, args: tuple = ()) -> list[tuple]:
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return conn.execute(query, args).fetchall()
        finally:
            conn.close()
    except Exception:
        return []


def _numeric(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def high_priority_identities(
    events_db: Path,
    runtime_db: Path | None = None,
    *,
    min_weight: float = CRITICAL_IDENTITY_WEIGHT,
    min_priority: int = CRITICAL_IDENTITY_PRIORITY,
) -> dict[str, dict]:
    """Return target aliases for persistent/high-priority identities (read-only).

    Reads durable identity definitions from cointos (`objects` kind='identities')
    and live instance records from cointos-scheduler (`records` kind='instances').
    An identity qualifies when its resolved weight or configured priority is at
    or above the critical threshold. Aliases include the identity id, its runtime
    instance id, and its name/title so an outage can be matched however it is
    reported.
    """
    found: dict[str, dict] = {}

    def _add_fields(
        record_id: str,
        *,
        state: object,
        weight_raw: object,
        priority_raw: object,
        aliases_raw: tuple[object, ...],
        default_weight: float | None,
    ) -> None:
        if state in ("deleted", "stopped"):
            return
        priority = _numeric(priority_raw)
        if priority is None and default_weight is not None:
            priority = default_weight
        if priority is None or priority <= 0:
            return
        if priority < min_weight and priority < min_priority:
            return
        entry = {
            "id": record_id,
            "priority": priority,
            "state": state,
        }
        aliases = {record_id, *aliases_raw}
        if record_id.startswith("identity:"):
            aliases.add(record_id.split(":", 1)[1])
        for alias in aliases:
            if isinstance(alias, str) and alias:
                found.setdefault(alias, entry)

    def _add(record_id: str, body: dict, *, default_weight: float | None) -> None:
        if not isinstance(body, dict):
            return
        definition = body.get("definition") if isinstance(body.get("definition"), dict) else body
        _add_fields(
            record_id,
            state=body.get("state"),
            weight_raw=definition.get("weight"),
            priority_raw=definition.get("priority"),
            aliases_raw=(
                body.get("instance"),
                definition.get("instance"),
                definition.get("name"),
                definition.get("title"),
                body.get("title"),
            ),
            default_weight=default_weight,
        )

    for record_id, raw in _read_sqlite_rows(
        events_db, "SELECT id, body FROM objects WHERE kind='identities'"
    ):
        try:
            body = json.loads(raw)
        except (TypeError, ValueError):
            continue
        _add(str(record_id), body, default_weight=DEFAULT_IDENTITY_WEIGHT)

    if runtime_db is not None:
        # Project only scalar identity fields in SQLite so multi-MiB instance histories
        # never enter Python heap under cointos-health-sidecar.service's 256M MemoryMax.
        instance_rows = _read_sqlite_rows(
            runtime_db,
            "SELECT id, "
            "json_extract(body, '$.state'), "
            "CASE WHEN json_type(body, '$.definition') = 'object' THEN "
            "  CASE WHEN json_type(body, '$.definition.weight') IN ('integer', 'real') THEN json_extract(body, '$.definition.weight') END "
            "WHEN json_type(body, '$.weight') IN ('integer', 'real') THEN json_extract(body, '$.weight') END, "
            "CASE WHEN json_type(body, '$.definition') = 'object' THEN "
            "  CASE WHEN json_type(body, '$.definition.priority') IN ('integer', 'real') THEN json_extract(body, '$.definition.priority') END "
            "WHEN json_type(body, '$.priority') IN ('integer', 'real') THEN json_extract(body, '$.priority') END, "
            "CASE WHEN json_type(body, '$.instance') = 'text' THEN json_extract(body, '$.instance') END, "
            "CASE WHEN json_type(body, '$.definition') = 'object' AND json_type(body, '$.definition.instance') = 'text' "
            "  THEN json_extract(body, '$.definition.instance') END, "
            "CASE WHEN json_type(body, '$.definition') = 'object' THEN "
            "  CASE WHEN json_type(body, '$.definition.name') = 'text' THEN json_extract(body, '$.definition.name') END "
            "WHEN json_type(body, '$.name') = 'text' THEN json_extract(body, '$.name') END, "
            "CASE WHEN json_type(body, '$.definition') = 'object' AND json_type(body, '$.definition.title') = 'text' "
            "  THEN json_extract(body, '$.definition.title') END, "
            "CASE WHEN json_type(body, '$.title') = 'text' THEN json_extract(body, '$.title') END "
            "FROM records WHERE kind='instances' "
            "AND json_valid(body) AND json_type(body) = 'object' "
            "AND COALESCE(json_extract(body, '$.state'), '') NOT IN ('deleted', 'stopped')",
        )
        for (
            record_id, state, weight_raw, priority_raw,
            body_instance, def_instance, def_name, def_title, body_title,
        ) in instance_rows:
            rec_str = str(record_id)
            default_weight = DEFAULT_IDENTITY_WEIGHT if rec_str.startswith("identity:") else None
            _add_fields(
                rec_str,
                state=state,
                weight_raw=weight_raw,
                priority_raw=priority_raw,
                aliases_raw=(body_instance, def_instance, def_name, def_title, body_title),
                default_weight=default_weight,
            )

    return found


def is_high_priority_target(
    target: str,
    identities: dict[str, dict],
    details: dict | None = None,
) -> bool:
    """True when an alert target or its details reference a high-priority identity."""
    candidates = {target}
    if isinstance(details, dict):
        for field_name in ("identity", "execution", "instance"):
            value = details.get(field_name)
            if isinstance(value, str) and value:
                candidates.add(value)
    return bool(candidates & identities.keys())


def is_critical_outage(
    event_type: str,
    target: str,
    identities: dict[str, dict],
    details: dict | None = None,
) -> bool:
    """Classify an alert as critical (core service, push lag, or priority identity)."""
    if event_type == PUSH_LAG_EVENT_TYPE:
        return True
    if event_type in CORE_OUTAGE_EVENT_TYPES and target in CORE_SERVICE_TARGETS:
        return True
    return is_high_priority_target(target, identities, details)


def check_push_lag(
    events_db: Path,
    runtime_db: Path,
    *,
    max_behind: int = PUSH_LAG_MAX_BEHIND,
) -> dict | None:
    """Compare cointos' durable push cursor with the scheduler's lifecycle sequence.

    Returns None when either database is absent, the cursor is unset, or the
    scheduler has no lifecycle events yet. Otherwise returns a snapshot with the
    cursor position, latest lifecycle seq, how many lifecycle events are
    unprocessed, and whether an unprocessed `context.exhausted` is pending.
    """
    if not events_db.is_file() or not runtime_db.is_file():
        return None
    rows = _read_sqlite_rows(
        events_db,
        "SELECT body FROM objects WHERE kind='runtime_cursors' AND id='push'",
    )
    if not rows:
        return None
    try:
        cursor_body = json.loads(rows[0][0])
    except (TypeError, ValueError):
        return None
    if not isinstance(cursor_body, dict):
        return None
    after = cursor_body.get("after")
    if isinstance(after, bool) or not isinstance(after, int):
        return None

    ordered = tuple(sorted(LIFECYCLE_KINDS))
    placeholders = ",".join("?" for _ in ordered)
    latest_rows = _read_sqlite_rows(
        runtime_db,
        f"SELECT MAX(seq) FROM events WHERE kind IN ({placeholders})",
        ordered,
    )
    latest_seq = latest_rows[0][0] if latest_rows else None
    if latest_seq is None:
        return None
    latest_seq = int(latest_seq)

    unprocessed = _read_sqlite_rows(
        runtime_db,
        f"SELECT COUNT(*), MIN(at) FROM events WHERE seq > ? AND seq <= ? "
        f"AND kind IN ({placeholders})",
        (after, latest_seq, *ordered),
    )
    if not unprocessed:
        return None
    behind, oldest_at = int(unprocessed[0][0]), unprocessed[0][1]
    if not isinstance(oldest_at, (int, float)):
        oldest_at = None

    exhausted_rows = _read_sqlite_rows(
        runtime_db,
        "SELECT seq, at FROM events WHERE kind='context.exhausted' AND seq > ? AND seq <= ? "
        "ORDER BY seq LIMIT 1",
        (after, latest_seq),
    )
    context_exhausted = None
    if exhausted_rows:
        context_exhausted = {"seq": int(exhausted_rows[0][0]), "at": exhausted_rows[0][1]}

    return {
        "cursor_after": after,
        "latest_seq": latest_seq,
        "behind": behind,
        "max_behind": max_behind,
        "oldest_unprocessed_at": oldest_at,
        "context_exhausted": context_exhausted,
    }


def probe_http(url: str, token: str | None = None, timeout: float = 5.0) -> tuple[bool, str]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(256)
            return True, f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)[:200]


def check_kv_cache_misses(
    runtime_db: Path,
    last_rowid: int,
    *,
    min_prompt_tokens: int = 16384,
    max_reuse_ratio: float = 0.50,
    min_uncached_tokens: int = 8192,
    max_idle_seconds: float = 900.0,
    min_shrink_ratio: float = 0.90,
    engine_started_at: float | None = None,
) -> tuple[int, list[dict]]:
    if not runtime_db.is_file():
        return last_rowid, []
    misses: list[dict] = []
    new_rowid = last_rowid
    try:
        conn = sqlite3.connect(f"file:{runtime_db}?mode=ro", uri=True, timeout=5)
        try:
            if last_rowid == 0:
                row = conn.execute("SELECT MAX(rowid) FROM records WHERE kind='metrics'").fetchone()
                return (int(row[0]) if row and row[0] is not None else 0), []
            rows = conn.execute(
                "SELECT rowid, id, body FROM records WHERE kind='metrics' AND rowid > ? ORDER BY rowid LIMIT 100",
                (last_rowid,),
            ).fetchall()
            for rowid, rec_id, raw in rows:
                new_rowid = max(new_rowid, int(rowid))
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if item.get("location") != "local":
                    continue
                ratio = item.get("cache_reuse_ratio")
                cached = item.get("cached_tokens")
                prompt = item.get("prompt_tokens")
                if prompt is None and isinstance(cached, (int, float)) and isinstance(ratio, (int, float)) and ratio > 0:
                    prompt = int(round(cached / ratio))
                if not isinstance(prompt, (int, float)) or not isinstance(ratio, (int, float)):
                    continue
                uncached = int(prompt - (cached or 0))
                if not (prompt >= min_prompt_tokens and ratio < max_reuse_ratio and uncached >= min_uncached_tokens):
                    continue
                instance = item.get("instance")
                if not instance:
                    continue
                cache_identity = item.get("cache_identity")
                if not cache_identity:
                    external = conn.execute(
                        "SELECT 1 FROM records WHERE kind='instances' AND id=? "
                        "AND json_extract(body, '$.driver')='external'", (instance,),
                    ).fetchone()
                    if external:
                        # Legacy shared bindings cannot establish a preceding cache client.
                        continue
                prev_row = conn.execute(
                    "SELECT id, body FROM records "
                    "WHERE kind='metrics' AND rowid < ? "
                    "AND json_extract(body, '$.instance') = ? "
                    "AND json_extract(body, '$.location') = 'local' "
                    "AND json_extract(body, '$.cache_identity') IS ? "
                    "AND json_extract(body, '$.backend') IS ? "
                    "AND json_extract(body, '$.prompt_tokens') IS NOT NULL "
                    "ORDER BY rowid DESC LIMIT 1",
                    (rowid, instance, cache_identity, item.get("backend")),
                ).fetchone()
                if prev_row is None:
                    # Brand-new instance's first local turn: expected cold prefill.
                    continue
                try:
                    prev_item = json.loads(prev_row[1])
                except ValueError:
                    continue
                idle_seconds: float | None = None
                cur_ts = item.get("recorded_at")
                prev_ts = prev_item.get("recorded_at")
                if isinstance(cur_ts, (int, float)) and isinstance(prev_ts, (int, float)):
                    if isinstance(engine_started_at, (int, float)) and prev_ts < float(engine_started_at) <= cur_ts:
                        # Local inference engine restarted or switched since the previous turn:
                        # volatile KV cache did not survive, so the first post-restart turn cold-prefills.
                        continue
                    # recorded_at is end-of-turn, so idle time is measured from this turn's
                    # start. Using both end times would count a slow turn's own duration as
                    # idle and silently suppress genuinely slow-turn misses past the limit.
                    wall = item.get("wall_seconds")
                    turn_start = cur_ts - wall if isinstance(wall, (int, float)) and wall > 0 else cur_ts
                    idle_seconds = max(0.0, float(turn_start - prev_ts))
                    if idle_seconds > max_idle_seconds:
                        # Cold episode start after continuation_seconds idle expiry.
                        continue
                prev_prompt = prev_item.get("prompt_tokens")
                if isinstance(prev_prompt, (int, float)) and prev_prompt > 0 and prompt < (prev_prompt * min_shrink_ratio):
                    # Significant prompt shrink indicates compaction or episode reset.
                    continue
                missing_prefix = None
                prompt_shrink = None
                if isinstance(prev_prompt, (int, float)) and prev_prompt > 0:
                    # New input needs prefill even with a fully retained cache. Measure
                    # missing prior-prefix tokens so a large append alone cannot alert.
                    missing_prefix = max(0, min(prompt, prev_prompt) - (cached or 0))
                    if missing_prefix < min_uncached_tokens:
                        continue
                    prompt_shrink = max(0, int(prev_prompt - prompt))
                misses.append({
                    "metric_id": rec_id,
                    "previous_metric_id": prev_row[0],
                    "instance": instance,
                    "cache_identity": cache_identity,
                    "backend": item.get("backend"),
                    "prompt_tokens": int(prompt),
                    "cached_tokens": int(cached or 0),
                    "uncached_tokens": uncached,
                    "cache_reuse_ratio": round(float(ratio), 4),
                    "first_output_seconds": item.get("first_output_seconds"),
                    "prev_prompt_tokens": int(prev_prompt) if isinstance(prev_prompt, (int, float)) else None,
                    "idle_seconds": round(idle_seconds, 1) if idle_seconds is not None else None,
                    "missing_prefix_tokens": int(missing_prefix) if missing_prefix is not None else None,
                    "prompt_shrink_tokens": prompt_shrink,
                    # Token counts cannot prove prefix equality or compaction. Even a
                    # small shrink can change an early prefix; keep the alert rather
                    # than silently treating all shrinking prompts as expected work.
                    "prefix_loss_classification": (
                        "prompt_shrink_prefix_change_possible" if prompt_shrink
                        else "cause_unknown"
                    ),
                })
        finally:
            conn.close()
    except Exception as exc:
        LOG.warning("KV cache metric check failed: %s", exc)
    return new_rowid, misses


def diagnostic_candidates(event, preferred=None, runtime_db=None):
    """Use the standalone router even when the scheduler service is unavailable."""
    from cointos_router import route, alternatives
    from cointos_router.policy import backend_provider
    preferred = (preferred or DEFAULT_DIAG_MODEL or "").strip()
    runtime_db = Path(runtime_db or DEFAULT_RUNTIME_DB)
    try:
        config = json.loads((runtime_db.parent / 'controller.json').read_text())['config']
        backends = {name: dict(info) for name, info in config['backends'].items()
                    if info.get('mode') == 'opencode'}
    except (OSError, ValueError, KeyError):
        backends = {}
        if preferred and '/' in preferred:
            backends[preferred] = {
                'mode': 'opencode', 'location': 'hosted',
                'provider': preferred.split('/')[0], 'model': preferred.split('/', 1)[1],
            }
    # Explicit host preferences may precede the scheduler's discovery snapshot.
    if preferred:
        backends.setdefault(preferred, {'mode': 'opencode', 'location': 'hosted',
                                       'provider': preferred.split('/')[0],
                                       'model': preferred.split('/', 1)[-1]})
    excluded = set(_CFG.get('excluded_providers', ()))
    backends = {name: info for name, info in backends.items()
                if backend_provider(name, info) not in excluded}
    if not backends:
        return []
    failed_backend = (event.get('details') or {}).get('backend')
    try:
        with sqlite3.connect(runtime_db.resolve().as_uri()+'?mode=ro', uri=True, timeout=2) as db:
            if not failed_backend:
                row = db.execute("SELECT json_extract(body,'$.backend') FROM records WHERE kind='instances' AND id=?",(event.get('target'),)).fetchone()
                failed_backend = row[0] if row else None
    except sqlite3.Error:pass
    if (event.get('details') or {}).get('reason') == 'access_refused' and failed_backend:
        failed_provider = backend_provider(failed_backend, backends.get(failed_backend,{}))
        backends = {name:info for name,info in backends.items() if backend_provider(name,info) != failed_provider}
    options = {'station':{'directory':str(DEFAULT_STATE_DIR)}, 'selector':'hosted_default',
               'config': {'roles': {'hosted_standard': preferred}} if preferred else {}}
    first = route(backends, **options).backend
    return [first, *alternatives(backends, first, **options)]


def diagnostic_sessions(state_dir=DEFAULT_STATE_DIR):
    directory = Path(state_dir) / "sessions"
    records = []
    for path in directory.glob("*.json"):
        try:
            record = json.loads(path.read_text())
            if record.get("session_id"):
                records.append(record)
        except (OSError, ValueError):
            continue
    return sorted(records, key=lambda item: item.get("updated_at", 0), reverse=True)


def reply_diagnostic(text, incident=None, state_dir=DEFAULT_STATE_DIR):
    records = diagnostic_sessions(state_dir)
    if incident:
        records = [item for item in records if item["incident"] == incident]
    if not records:
        raise ValueError("No recorded diagnostic conversation. Use health-reply --list to see available incidents.")
    from cointos_router.policy import REMOVED_PROVIDERS
    if DEFAULT_DIAG_MODEL.split('/', 1)[0] in REMOVED_PROVIDERS:
        raise ValueError("Configure a supported provider for diagnostic replies.")
    record = records[0]
    # Resume the retained conversation with the currently configured model.
    # No fallback replay is safe once a conversation has performed work.
    env = dict(os.environ, KT_ACTOR="cointos-health",
               COINTOS_HEALTH_DIAGNOSTIC_DEPTH=str(record.get("depth", 0) + 1))
    key = json.dumps([record.get("type"), record.get("target"), record.get("depth", 0)],
                     separators=(",", ":"))
    directory = Path(state_dir) / "diagnostic-locks"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / (hashlib.sha256(key.encode()).hexdigest() + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This diagnostic is still running. Reply after its current turn finishes.") from None
        return subprocess.call([DEFAULT_OPENCODE_BIN, "run", "--auto", "--session", record["session_id"],
                                "--model", DEFAULT_DIAG_MODEL, text], cwd=str(state_dir), env=env,
                               pass_fds=(lock.fileno(),))


def run_diagnostic(event, prompt, preferred=None):
    """Admit one responder and one escalation per incident, without recursive fan-out."""
    try:
        depth = int(os.environ.get("COINTOS_HEALTH_DIAGNOSTIC_DEPTH", "0"))
    except ValueError:
        depth = -1
    if depth not in (0, 1):
        LOG.error("Diagnostic escalation depth exhausted or invalid; retain the incident with its current responder.")
        return 1
    key = json.dumps([event.get("type"), event.get("target"), depth], separators=(",", ":"))
    lock_dir = DEFAULT_STATE_DIR / "diagnostic-locks"
    lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Keep lock files: unlinking one would let contenders lock different inodes.
    with (lock_dir / (hashlib.sha256(key.encode()).hexdigest() + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.warning("Diagnostic already active for %s:%s at depth %d; coalescing.",
                        event.get("type"), event.get("target"), depth)
            return 0
        env = dict(os.environ, COINTOS_HEALTH_DIAGNOSTIC_DEPTH=str(depth + 1))
        role = ("You are the first responder; at most one escalation is allowed."
                if depth == 0 else
                "You are the escalation responder. Do not launch another diagnostic or escalation. "
                "Continue repair here and retain any unresolved obligations.")
        return _run_routed_diagnostic(event, role + "\n\n" + prompt, preferred, env, lock.fileno())


def _run_routed_diagnostic(event, prompt, preferred, env, lock_fd):
    """A bootstrap error tries another routed model; useful output forbids replay."""
    rejected_providers = set()
    for model in diagnostic_candidates(event, preferred):
        provider = model.split('/')[0]
        if provider in rejected_providers:continue
        process = subprocess.Popen([DEFAULT_OPENCODE_BIN,'run','--auto','--format','json','--model',model,prompt],
                                   stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,env=env,
                                   pass_fds=(lock_fd,))
        usable = False
        errors = []
        for line in process.stdout:
            print(line, end='', flush=True)
            try:
                record = json.loads(line)
                session_id = record.get('sessionID') or (record.get('part') or {}).get('sessionID')
                if session_id and event.get('id'):
                    directory = DEFAULT_STATE_DIR / 'sessions'
                    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                    # Hash the filename so externally supplied event IDs cannot escape it.
                    path = directory / (hashlib.sha256(event['id'].encode()).hexdigest() + '.json')
                    temporary = path.with_suffix(f'.{os.getpid()}.tmp')
                    temporary.write_text(json.dumps({'incident': event['id'], 'session_id': session_id,
                        'model': model, 'summary': event.get('summary', ''), 'updated_at': time.time(),
                        'type': event.get('type'), 'target': event.get('target'),
                        'depth': int(env.get('COINTOS_HEALTH_DIAGNOSTIC_DEPTH', '1')) - 1}))
                    temporary.replace(path)
                kind = record.get('type')
                if kind == 'error':errors.append(str(record.get('error',record)))
                elif kind in ('text','reasoning'):
                    usable = usable or bool((record.get('part') or {}).get('text'))
                elif kind not in ('step_start','step_finish'):
                    usable = True  # Includes every tool attempt and unknown output.
            except ValueError:
                if 'error:' in line.lower():errors.append(line)
                elif line.strip():usable = True
        code = process.wait()
        if usable:return code or (1 if errors else 0)
        rejected_providers.add(provider)
        LOG.warning('Diagnostic backend %s produced no usable first response; trying router fallback.',model)
    return 1


def build_diag_command(event: dict, prompt: str) -> list[str]:
    """Build the diagnostic agent command, isolated in its own transient systemd user scope when available.

    `cointos-health-sidecar.service` enforces tight daemon limits (`MemoryMax=256M`, `CPUQuota=15%`).
    Launching `opencode run` in a separate transient user scope prevents diagnostic agents from
    thrashing host swap under the sidecar's 256 MiB cgroup cap or being killed on sidecar restart.
    Surviving scopes must also be adopted by HealthSidecar to preserve spawn bounds.
    Bounding swap (`MemorySwapMax=512M`) and runtime (`RuntimeMaxSec=1800`) prevents an orphaned or
    runaway diagnostic child from exhausting host swap and driving system-wide memory PSI stalls.
    """
    base_cmd = ["env", "KT_ACTOR=cointos-health", sys.executable, "-m", "cointos.health_sidecar",
                "--run-diagnostic", json.dumps(event), "--diagnostic-prompt", prompt]
    systemd_run = shutil.which("systemd-run")
    if systemd_run and (os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        unit = _diag_scope_unit(event)
        return [
            systemd_run,
            "--user",
            "--scope",
            "--quiet",
            "--collect",
            f"--unit={unit.removesuffix('.scope')}",
            "-p",
            "MemoryHigh=3G",
            "-p",
            "MemoryMax=4G",
            "-p",
            "MemorySwapMax=512M",
            "-p",
            "RuntimeMaxSec=1800",
            "-p",
            "TimeoutStopSec=15",
            "--",
            *base_cmd,
        ]
    return base_cmd


def _diag_scope_unit(event: dict) -> str:
    suffix = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(event.get("id") or int(time.time()))).strip("-")[:48]
    return f"cointos-health-diag-{suffix}.scope"


def _list_diag_scopes() -> set[str] | None:
    """Return live diagnostic scopes, or None when manager state is unknown."""
    systemctl = shutil.which("systemctl")
    if not systemctl or not (os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return set()
    try:
        result = subprocess.run(
            [systemctl, "--user", "list-units", "--all", "--plain", "--no-legend",
             "--no-pager", "cointos-health-diag-*.scope"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if result.returncode:
            return None
        scopes = set()
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) < 4 or not fields[0].startswith("cointos-health-diag-") or not fields[0].endswith(".scope"):
                continue
            if fields[2] not in ("inactive", "failed"):
                scopes.add(fields[0])
        return scopes
    except (OSError, subprocess.TimeoutExpired):
        return None


def _extract_scope_unit(cmd: list[str]) -> str | None:
    """Return the transient `.scope` unit name from a `systemd-run --scope` command, if present."""
    for arg in cmd:
        if arg == "--":
            break
        if arg.startswith("--unit="):
            name = arg.split("=", 1)[1].strip()
            if name:
                return name if name.endswith(".scope") else f"{name}.scope"
    return None


def _stop_diag_scope(unit: str) -> None:
    """Stop a finished diagnostic scope so orphaned child processes cannot linger in its cgroup."""
    systemctl = shutil.which("systemctl")
    if not systemctl or not unit:
        return
    try:
        subprocess.run(
            [systemctl, "--user", "stop", "--no-block", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


HEALTH_REPAIR_POLICY = """David authorises investigation and safe reversible repairs of CointOS, host health, inference/runtime services and their dependencies, including Gufo and related repositories. Continue within this standing authority without asking for repository-scope permission again. Never access ~/Work/ or ~/Personal/, including through symlinks or copies. Preserve user work, explicit holds and maintenance windows, and keep inference available during diagnosis. Existing access controls still apply.

Restart coordination policy: benign or gradual RSS growth above threshold while services are healthy (no OOM, no unresponsiveness, no active memory pressure) is not an immediate-restart emergency. Planned scheduler or controller tuning restarts (such as applying malloc or unit edits) must coordinate with active runtime/measurement owners (check live telemetry and active ephemera, wait for active turns/measurement blocks to finish, and use the existing maintenance mechanism rather than interrupting live work mid-run). Preserve memory detectors and wakes; do not add speculative operator approval gates.

Evidence and causal attribution policy: never attribute a resource condition or alert to a named workload or process without direct measured correlation. High swap occupancy is a capacity fact, not evidence of active thrashing, memory pressure, or a culprit; require measured swap-in/out rates (`pswpin`/`pswpout` deltas), memory PSI, timestamp alignment, and per-process `VmSwap` attribution before claiming cause or pressure.

Autonomous Telegram notification policy: waking a diagnostic agent is distinct from notifying David. Contact David only for a major ongoing problem that needs his attention or a concrete action only he can take. Routine diagnosis, repairs, resolved incidents, brief prefills, uncertainty about a cause, and benign states (such as cold parked swap pages with abundant MemAvailable, near-zero memory PSI, idle swap I/O, and healthy inference) stay silent — do not send a report that contradicts itself by saying the system is healthy, and do not request privileged host changes (such as adding swapfiles) for benign parked swap. Continue investigating unresolved causes without sending an uncertainty report. Do not ask David to reauthorise investigation or repairs already covered above. A failed escalation alone does not require his attention. For a qualifying major problem, explain the current impact and exact action needed once; do not repeat unchanged reports. Answer direct user questions through their originating channel.
"""

SIDECAR_ORIENTATION = f"""This is the persistent private knowledge tree of the independent CointOS Health Sidecar agent.

Your responsibility after every failure is to persist until the system is repaired and the cause is addressed with a regression check that prevents recurrence. Escalation supports this responsibility; unavailable or failed escalation never ends the repair obligation. Maintain current root causes, verified remedies and remaining blockers in this knowledge tree. Verify actual forward progress and preserve unfinished obligations.

{HEALTH_REPAIR_POLICY}"""


_MAINTENANCE_DEPENDENCIES = {
    'service.unresponsive': {'local-inference': ['inference'], 'halogen': ['inference'],
                             'cointos': ['cointos', 'scheduler'], 'cointos-scheduler': ['scheduler']},
    'pipeline.delivery_stuck': {'cointos': ['cointos', 'scheduler']},
    'pipeline.push_broken': {'cointos': ['cointos', 'scheduler']},
    'pipeline.push_lag': {'cointos': ['cointos', 'scheduler']},
    'pipeline.request_hanging': {'cointos-scheduler': ['scheduler']},
    'pipeline.inference_stalled': {'cointos-scheduler': ['scheduler', 'inference']},
}


def ensure_knowledge_tree(state_dir: Path) -> Path:
    """Ensure the sidecar has its own persistent private .knowledge tree."""
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    kt_dir = state_dir / ".knowledge"
    kt_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for branch in ("how", "what", "where", "why", "does", "is"):
        (kt_dir / branch).mkdir(parents=True, exist_ok=True)
    orient = kt_dir / "where" / "am" / "i.md"
    if not orient.exists():
        orient.parent.mkdir(parents=True, exist_ok=True)
        orient.write_text(SIDECAR_ORIENTATION, encoding="utf-8")
        os.chmod(orient, 0o600)
    return kt_dir


class HealthSidecar:
    def __init__(
        self,
        *,
        state_dir: Path = DEFAULT_STATE_DIR,
        cooldown_seconds: float = 300.0,
        global_spawn_cooldown_seconds: float = 120.0,
        unresponsive_seconds: float = 60.0,
        events_rss_mb: float = 900.0,
        runtime_rss_mb: float = 1500.0,
        swap_pct_limit: float = 80.0,
        swap_critical_pct: float = 95.0,
        swap_alert_mem_avail_gb: float = 12.0,
        min_mem_avail_gb: float = 12.0,
        min_disk_free_gb: float = 15.0,
        disk_critical_free_gb: float = 6.0,
        dry_run: bool = False,
        max_concurrent_agents: int = 2,
        events_db: Path | None = None,
        runtime_db: Path | None = None,
        scheduler_config: Path | None = None,
        cointos_config: Path | None = None,
        min_priority_weight: float = CRITICAL_IDENTITY_WEIGHT,
        min_priority_value: int = CRITICAL_IDENTITY_PRIORITY,
    ) -> None:
        self.state_dir = state_dir
        self.knowledge_dir = ensure_knowledge_tree(state_dir)
        self.events_log = state_dir / "events.jsonl"
        self.state_file = state_dir / "state.json"
        self.cooldown_seconds = cooldown_seconds
        self.global_spawn_cooldown_seconds = global_spawn_cooldown_seconds
        self.unresponsive_seconds = unresponsive_seconds
        self.events_rss_mb = events_rss_mb
        self.runtime_rss_mb = runtime_rss_mb
        self.swap_pct_limit = swap_pct_limit
        self.swap_critical_pct = swap_critical_pct
        self.swap_alert_mem_avail_gb = swap_alert_mem_avail_gb
        self.min_mem_avail_gb = min_mem_avail_gb
        self.min_disk_free_gb = min_disk_free_gb
        self.disk_critical_free_gb = disk_critical_free_gb
        self.dry_run = dry_run
        self.max_concurrent_agents = max_concurrent_agents
        self.events_db = events_db if events_db is not None else DEFAULT_EVENTS_DB
        self.runtime_db = runtime_db if runtime_db is not None else DEFAULT_RUNTIME_DB
        self.scheduler_config = scheduler_config if scheduler_config is not None else DEFAULT_SCHEDULER_CONFIG
        self.cointos_config = cointos_config if cointos_config is not None else DEFAULT_COINTOS_CONFIG
        self.min_priority_weight = min_priority_weight
        self.min_priority_value = min_priority_value
        self._lock = threading.Lock()
        self._unresponsive_since: dict[str, float] = {}
        self._wedged_since: dict[str, float] = {}
        self._stuck_delivery_since: dict[str, float] = {}
        self._last_idle_telemetry_at: dict[str, float] = {}
        self._push_broken_since: float | None = None
        self._push_lag_since: float | None = None
        self._push_exhausted_since: float | None = None
        self._active_agents: dict[str, subprocess.Popen] = {}
        self._active_units: dict[str, str] = {}
        self._active_severities: dict[str, str] = {}
        self._agent_started: dict[str, float] = {}
        self._critical_crash_floor: dict[str, float] = {}
        self._high_priority_lock = threading.Lock()
        self._high_priority_cache: tuple[float, dict[str, dict]] | None = None
        self._state = self._load_state()
        # Key by unit, not event key: legacy duplicates each consume a slot.
        self._adopted_scopes: dict[str, tuple[str | None, str]] = {}
        self._scopes_known = False
        self._adopt_diag_scopes()

    def _adopt_diag_scopes(self) -> None:
        scopes = _list_diag_scopes()
        self._scopes_known = scopes is not None
        if scopes is None:
            return  # Retain prior accounting and fail closed until the next refresh.
        owned = set(self._active_units.values())
        survivors = scopes - owned
        self._adopted_scopes = {
            unit: info for unit, info in self._adopted_scopes.items() if unit in survivors
        }
        missing = survivors - self._adopted_scopes.keys()
        if not missing:
            return
        recovered = {}
        try:
            # Stream the durable pre-launch events; do not load the whole log.
            with self.events_log.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        event = json.loads(line)
                        if not isinstance(event, dict) or not event.get("id"):
                            continue
                        unit = _diag_scope_unit(event)
                        if unit in missing and isinstance(event.get("type"), str) and isinstance(event.get("target"), str):
                            recovered[unit] = (
                                f"{event['type']}:{event['target']}",
                                event.get("severity") or SEVERITY_CRITICAL,
                            )
                    except ValueError:
                        continue
        except OSError:
            pass
        for unit in missing:
            # Unknown responders consume capacity and block potential duplicates.
            self._adopted_scopes[unit] = recovered.get(unit, (None, SEVERITY_CRITICAL))

    def _load_state(self) -> dict:
        if not self.state_file.is_file():
            return {"cooldowns": {}, "metrics_rowid": 0}
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("cooldowns", {})
                data.setdefault("metrics_rowid", 0)
                return data
        except (OSError, ValueError):
            pass
        return {"cooldowns": {}, "metrics_rowid": 0}

    def _save_state(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.state_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self._state, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.state_file)

    def _mirror_to_cointos(self, event: dict) -> None:
        tok = _read_token(DEFAULT_EVENTS_TOKEN_FILE)
        if not tok:
            return
        headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
        try:
            req = urllib.request.Request(
                f"{DEFAULT_EVENTS_URL.rstrip('/')}/streams",
                data=json.dumps({"id": HEALTH_STREAM}).encode("utf-8"),
                method="POST",
                headers=headers,
            )
            try:
                urllib.request.urlopen(req, timeout=3).read()
            except urllib.error.HTTPError:
                pass
            ev_req = urllib.request.Request(
                f"{DEFAULT_EVENTS_URL.rstrip('/')}/events",
                data=json.dumps({
                    "stream": HEALTH_STREAM,
                    "type": event["type"],
                    "id": event["id"],
                    "payload": event,
                }).encode("utf-8"),
                method="POST",
                headers=headers,
            )
            urllib.request.urlopen(ev_req, timeout=3).read()
        except Exception:
            pass

    def _reap_agents(self) -> None:
        now = time.time()
        for key in list(self._active_agents):
            proc = self._active_agents[key]
            if proc.poll() is not None:
                LOG.info("Diagnostic agent for %s exited (rc=%s).", key, proc.returncode)
                self._active_agents.pop(key, None)
                unit = self._active_units.pop(key, None)
                severity = self._active_severities.pop(key, None)
                started = self._agent_started.pop(key, None)
                if (
                    severity == SEVERITY_CRITICAL
                    and proc.returncode not in (0, None)
                    and started is not None
                    and (now - started) < CRITICAL_CRASH_FLOOR_SECONDS
                ):
                    # A diagnostic that dies immediately gets a short anti-tight-loop
                    # floor, never a normal alert cooldown.
                    self._critical_crash_floor[key] = now + CRITICAL_CRASH_FLOOR_SECONDS
                    LOG.info("Critical diagnostic for %s crashed in %.1fs; next spawn in %.0fs.",
                             key, now - started, CRITICAL_CRASH_FLOOR_SECONDS)
                elif key in self._critical_crash_floor and self._critical_crash_floor[key] <= now:
                    self._critical_crash_floor.pop(key, None)
                if unit:
                    _stop_diag_scope(unit)
        self._adopt_diag_scopes()

    _ADVISORY_TYPES = ADVISORY_EVENT_TYPES

    def _high_priority_targets(self, now: float | None = None) -> dict[str, dict]:
        ts = time.time() if now is None else now
        cached = self._high_priority_cache
        if cached is not None and (ts - cached[0]) < 30.0:
            return cached[1]
        with self._high_priority_lock:
            cached = self._high_priority_cache
            if cached is not None and (ts - cached[0]) < 30.0:
                return cached[1]
            identities = high_priority_identities(
                self.events_db,
                self.runtime_db,
                min_weight=self.min_priority_weight,
                min_priority=self.min_priority_value,
            )
            self._high_priority_cache = (ts, identities)
            return identities

    def _effective_severity(
        self,
        event_type: str,
        target: str,
        severity: str,
        details: dict | None = None,
        *,
        now: float | None = None,
    ) -> str:
        """Elevate priority outages to critical; advisory alerts keep their tier."""
        if event_type in ADVISORY_EVENT_TYPES:
            return severity
        if severity == SEVERITY_CRITICAL:
            return severity
        if is_critical_outage(event_type, target, self._high_priority_targets(now), details):
            return SEVERITY_CRITICAL
        return severity

    def _launch_neon(self, key: str, event: dict) -> bool:
        self._reap_agents()
        now = time.time()
        severity = event.get("severity")
        critical = severity == SEVERITY_CRITICAL
        if not self._scopes_known or any(info[0] is None for info in self._adopted_scopes.values()):
            LOG.warning("Skipping diagnostic spawn for %s (surviving scope identity/state unknown).", key)
            return False
        if key in self._active_agents or any(info[0] == key for info in self._adopted_scopes.values()):
            LOG.info("Skipping diagnostic spawn for %s (diagnostic already active).", key)
            return False
        active_count = len(self._active_agents) + len(self._adopted_scopes)
        if not critical:
            last_spawn = float(self._state.get("last_spawn_at", 0.0))
            last_spawn_type = str(self._state.get("last_spawn_type", ""))
            bypass_advisory_cooldown = (
                event.get("type") not in self._ADVISORY_TYPES
                and last_spawn_type in self._ADVISORY_TYPES
            )
            if not bypass_advisory_cooldown and (now - last_spawn) < self.global_spawn_cooldown_seconds:
                LOG.info("Skipping diagnostic spawn for %s (global spawn cooldown %.0fs remaining).",
                         key, self.global_spawn_cooldown_seconds - (now - last_spawn))
                return False
            if active_count >= self.max_concurrent_agents:
                LOG.info("Skipping diagnostic spawn for %s (active=%d).", key, active_count)
                return False
        else:
            floor = self._critical_crash_floor.get(key)
            if floor is not None and now < floor:
                LOG.info("Skipping critical diagnostic spawn for %s (crash floor %.0fs remaining).",
                         key, floor - now)
                return False
            if active_count >= self.max_concurrent_agents:
                # Reserve one emergency slot for critical alerts, but never more
                # than one concurrently-running preemption of the normal bound.
                critical_active = sum(
                    1 for sev in (
                        *self._active_severities.values(),
                        *(info[1] for info in self._adopted_scopes.values()),
                    ) if sev == SEVERITY_CRITICAL
                )
                if critical_active or active_count >= self.max_concurrent_agents + 1:
                    LOG.info("Skipping critical diagnostic spawn for %s (active=%d, critical=%d).",
                             key, active_count, critical_active)
                    return False
        if self.dry_run:
            LOG.info("[dry-run] Would launch diagnostic agent for %s: %s", key, event["summary"])
            return False
        notify_cmd = f"{sys.executable} {Path(__file__).resolve()} --notify-telegram"
        escalation_cmd = shlex.join([sys.executable, '-m', 'cointos.health_sidecar', '--run-diagnostic',
            json.dumps(event), '--preferred-model', DEFAULT_ESCALATION_MODEL, '--diagnostic-prompt'])
        prompt = (
            f"CointOS Health Sidecar alert ({event['type']} on {event['target']}, severity={event['severity']}):\n"
            f"{event['summary']}\n\n"
            f"Event details:\n{json.dumps(event['details'], indent=2)}\n\n"
            "Instructions:\n"
            "Repair obligation: first verify whether this alert reflects an actual ongoing failure or a benign/resolved condition. If actual service/host health is fine (for example, cold parked swap with abundant MemAvailable, near-zero memory PSI, idle swap I/O, and healthy inference), stay silent and exit cleanly without notifying David or requesting privileged host changes. After every real failure, keep working until service is restored, the root cause is corrected and a regression check protects against recurrence. Escalation is assistance, never a dependency that excuses stopping. A failed escalation, a sent alert or temporary recovery does not complete this obligation. Verify actual forward progress and the fix; retain unresolved work. If genuinely blocked by permission, credentials or physical action, finish independent repairs and request the exact missing action without bypassing controls or destroying user work.\n"
            f"1. Your persistent private knowledge tree is `local:` ({self.knowledge_dir}). Check it first for prior incidents/patterns and update it with durable findings.\n"
            f"2. Diagnose the root cause using journalctl, /proc, free -h, live scheduler telemetry (GET {DEFAULT_RUNTIME_URL}/telemetry), and bounded read-only SQLite inspection of CointOS state (prefer kind='metrics' or ORDER BY rowid DESC LIMIT N; never fetchall() on kind='inference', which is multi-GiB and trips cgroup MemoryHigh). CointOS repo path: {REPO_DIR}.\n"
            "   Never declare a stalled agent healthy or recovered based on state=idle or active=True alone: verify real forward progress by observing generated_tokens/prefill_tokens advancing across two samples or a new completed turn in its transcript.\n"
            "   For swap/memory alerts, never treat swap occupancy alone as pressure or name a culprit from coincidence: measure two-sample `pswpin`/`pswpout` deltas, memory PSI, timestamp correlation, and per-process `VmSwap` before asserting any cause.\n"
            f"3. Standing repair authority and communication policy:\n{HEALTH_REPAIR_POLICY}\n"
            "A clean systemd stop is not authorization for maintenance. Check cointos maintenance status before restoring units; respect its named targets until expiry. Restore availability; do not weaken monitoring to make an alert disappear. Do not stop inference for diagnostics.\n"
            "4. If there is a clear, safe, reversible fix (e.g. unwedging a stuck process or fixing a CointOS code bug with tests), apply it and commit.\n"
            "5. Escalation policy: the first responder may launch one escalation; the escalation responder must continue repair without launching further diagnostics. Same-incident concurrent launches are coalesced by the runner. If anything is alarming — e.g. a core service or high-priority coin outage, cascading failures, repeated OOM/crashes, data integrity risk, ambiguous root cause, or a complex CointOS fix you are not 100% confident in — the first responder must IMMEDIATELY escalate through the model router by running:\n"
            f"   {escalation_cmd} \"<concise handoff: alert, findings, evidence, and what needs fixing>\"\n"
            f"   (run it from {self.state_dir} so it keeps the health knowledge tree and never touches private personal/work dirs).\n"
            "   If escalation fails authentication, retain the incident and continue safe reversible diagnosis/repair with the first responder. A failed escalation is not proof that the underlying incident requires operator intervention. Verify the selected provider credential source and worker isolation before asking for another login; never print credentials. If no safe repair is available, report the specific remaining blocker once.\n"
            "6. Apply the standing notification policy above. Continue the repair obligation after any qualifying report.\n"
            f"   Send a qualifying report via:\n"
            f"   {notify_cmd} \"<2-3 short lines: what broke + what action is needed>\""
        )
        prompt += (f"\nInclude incident {event['id']} in any report. The operator can use Telegram Reply "
                   "on your report or send /health followed by their message to the same bot.\n")
        log_dir = self.state_dir / "diag-logs"
        log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        log_path = log_dir / f"{int(time.time())}-{event['type'].replace('.', '_')}.log"
        cmd = build_diag_command(event, prompt)
        fh = log_path.open("w", encoding="utf-8")
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.state_dir),
            stdout=fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        fh.close()
        self._active_agents[key] = proc
        self._active_severities[key] = severity or SEVERITY_HIGH
        self._agent_started[key] = now
        unit = _extract_scope_unit(cmd)
        if unit:
            self._active_units[key] = unit
        self._state["last_spawn_at"] = now
        self._state["last_spawn_type"] = event.get("type", "")
        self._save_state()
        LOG.info("Launched diagnostic agent (pid=%d, log=%s) for %s.", proc.pid, log_path, key)
        return True

    def maintenance_window(self, event_type, target):
        """Return the active operator-approved window covering this target.

        This deliberately ignores the services' current systemd state. During an
        approved restore ramp systemd reports the unit ``active`` while it is
        still warming up and failing the sidecar's own probe.
        """
        from cointos.health_guardian import GUARDIAN_UNIT, read_window
        services = _MAINTENANCE_DEPENDENCIES.get(event_type, {}).get(target)
        if not services:
            return None
        window = read_window(os.getuid(), DEFAULT_PROFILE, GUARDIAN_UNIT.exists())
        if window and any(service in window['targets'] for service in services):
            return window
        return None

    def runtime_failure_window(self, details):
        """Return an approved window that explains a retryable transport failure.

        Stopping the scheduler or inference severs in-flight native streams. The
        worker records a retryable ``inference_error``, and while the scheduler
        proxy is down its in-place retries also surface as retryable
        ``request.interrupted`` facts without a deliberate-cancellation reason.
        Both resume after restore, so they are expected collateral of an
        operator-approved window, not an incident. A terminal ``request.failed``
        or a stall still alerts, and so does any other failure reason.
        """
        if not isinstance(details, dict):
            return None
        collateral = details.get('reason') == 'inference_error' or details.get('kind') == 'request.interrupted'
        if not collateral:
            return None
        from cointos.health_guardian import GUARDIAN_UNIT, read_window
        window = read_window(os.getuid(), DEFAULT_PROFILE, GUARDIAN_UNIT.exists())
        if window and {'scheduler', 'inference'} & set(window['targets']):
            return window
        return None

    def approved_outage(self, event_type, target):
        from cointos.health_guardian import service_units
        services = _MAINTENANCE_DEPENDENCIES.get(event_type, {}).get(target)
        if not services:
            return None
        window = self.maintenance_window(event_type, target)
        for service in services:
            if window and service in window['targets']:
                try:
                    state = subprocess.run(
                        ['/usr/bin/systemctl', '--user', 'is-active', service_units(DEFAULT_PROFILE)[service]],
                        capture_output=True, text=True, timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if state.stdout.strip() in ('deactivating', 'inactive', 'activating'):
                    return window
        return None

    def emit(self, event_type: str, target: str, severity: str, summary: str, details: dict) -> dict | None:
        key = f"{event_type}:{target}"
        now = time.time()
        severity = self._effective_severity(event_type, target, severity, details, now=now)
        critical = severity == SEVERITY_CRITICAL
        with self._lock:
            if not critical:
                last = float(self._state["cooldowns"].get(key, 0.0))
                eff_cooldown = (max(self.cooldown_seconds, 900.0) if self.cooldown_seconds > 0 else 0.0) if event_type in self._ADVISORY_TYPES else self.cooldown_seconds
                if (now - last) < eff_cooldown:
                    return None
            ev_id = "health_" + hashlib.sha256(f"{key}|{int(now)}|{summary}".encode("utf-8")).hexdigest()[:24]
            event = {
                "id": ev_id,
                "at": now,
                "at_local": datetime.now().astimezone().isoformat(timespec="seconds"),
                "type": event_type,
                "target": target,
                "severity": severity,
                "summary": summary,
                "details": details,
            }
            window = self.approved_outage(event_type, target)
            if not window and event_type == "inference.failure":
                window = self.runtime_failure_window(details)
            if window:
                event['maintenance'] = window
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with self.events_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, sort_keys=True) + "\n")
            if window:
                LOG.info("Approved maintenance %s for %s: %s", ev_id, target, window['reason'])
                return event
            LOG.warning("EMIT %s [%s/%s]: %s", ev_id, event_type, target, summary)
            self._mirror_to_cointos(event)
            launched = self._launch_neon(key, event)
            # Critical alerts are never cooldown-suppressed: the only suppression is
            # a duplicate concurrent diagnostic for the exact same key (plus the
            # short crash floor). Lower tiers retain their anti-spam bounds.
            if not critical and (launched or self.dry_run or event_type in self._ADVISORY_TYPES):
                self._state["cooldowns"][key] = now
                self._save_state()
            return event

    def check_push_lag_now(self, *, now: float | None = None) -> dict | None:
        """Emit a critical alert when the durable push cursor sustains lag.

        General lag (>5 pending lifecycle events) alerts when its oldest fact is
        60s old; an unprocessed context.exhausted fact alerts after 30s. Observation
        timers are fallbacks only when durable timestamps are unavailable.
        Healthy/unknown probes clear both timers.
        """
        ts = time.time() if now is None else now
        state = check_push_lag(self.events_db, self.runtime_db)
        if state is None:
            self._push_lag_since = None
            self._push_exhausted_since = None
            return None
        if self.maintenance_window(PUSH_LAG_EVENT_TYPE, "cointos"):
            # A backlog accumulated during approved downtime is not an incident.
            # Start a fresh observation clock once the window ends.
            self._push_lag_since = None
            self._push_exhausted_since = None
            return None

        lagging = state["behind"] > PUSH_LAG_MAX_BEHIND
        exhausted = state.get("context_exhausted") is not None
        if not lagging:
            self._push_lag_since = None
        elif self._push_lag_since is None:
            self._push_lag_since = ts
        if not exhausted:
            self._push_exhausted_since = None
        elif self._push_exhausted_since is None:
            self._push_exhausted_since = ts

        lag_elapsed = ts - self._push_lag_since if self._push_lag_since is not None else 0.0
        exhausted_elapsed = (
            ts - self._push_exhausted_since if self._push_exhausted_since is not None else 0.0
        )
        oldest_at = state.get("oldest_unprocessed_at")
        lag_age = ts - float(oldest_at) if isinstance(oldest_at, (int, float)) else 0.0
        exhaustion_at = (state.get("context_exhausted") or {}).get("at")
        exhaustion_age = ts - float(exhaustion_at) if isinstance(exhaustion_at, (int, float)) else 0.0
        # A progressing cursor can replace the entire backlog between probes.
        # Never assign a new fact the age of a previously observed pending fact.
        lag_elapsed = lag_age if isinstance(oldest_at, (int, float)) else lag_elapsed
        exhausted_elapsed = (
            exhaustion_age if isinstance(exhaustion_at, (int, float)) else exhausted_elapsed
        )
        lag_triggered = lagging and lag_elapsed >= PUSH_LAG_SUSTAINED_SECONDS
        exhausted_triggered = exhausted and exhausted_elapsed >= PUSH_LAG_EXHAUSTED_SUSTAINED_SECONDS
        if not (lag_triggered or exhausted_triggered):
            return None

        elapsed = max(
            lag_elapsed if lag_triggered else 0.0,
            exhausted_elapsed if exhausted_triggered else 0.0,
        )
        if elapsed < 0:
            elapsed = 0.0
        reason = []
        if lag_triggered:
            reason.append(f"cursor lags {state['behind']} lifecycle events")
        if exhausted_triggered:
            reason.append("context.exhausted unprocessed")
        details = {
            "cursor_after": state["cursor_after"],
            "latest_lifecycle_seq": state["latest_seq"],
            "behind": state["behind"],
            "elapsed_seconds": round(elapsed, 1),
            "context_exhausted": state.get("context_exhausted"),
            "oldest_unprocessed_at": state.get("oldest_unprocessed_at"),
        }
        return self.emit(
            PUSH_LAG_EVENT_TYPE,
            "cointos",
            SEVERITY_CRITICAL,
            f"Runtime push pipeline lagging for {int(elapsed)}s: " + "; ".join(reason),
            details,
        )

    def run_probes(self) -> list[dict]:
        emitted: list[dict] = []
        now = time.time()

        # 1. Service responsiveness + end-to-end zero-inference pipeline flex
        ev_tok = _read_token(DEFAULT_EVENTS_TOKEN_FILE)
        inf_target, inf_url, inf_procs, inf_is_halogen = resolve_local_inference_probe(
            scheduler_config=self.scheduler_config,
            cointos_config=self.cointos_config,
            fallback_url=DEFAULT_HALOGEN_URL,
        )
        for retired in _LOCAL_INFERENCE_TARGETS:
            if retired != inf_target:
                self._unresponsive_since.pop(retired, None)
                self._wedged_since.pop(retired, None)
        probes = [
            ("cointos", f"{DEFAULT_EVENTS_URL.rstrip('/')}/identities", ev_tok),
            ("cointos-scheduler", f"{DEFAULT_RUNTIME_URL.rstrip('/')}/backends", _read_token(DEFAULT_RUNTIME_TOKEN_FILE)),
            (inf_target, inf_url, None),
        ]
        if DEFAULT_MESSENGER_TOKEN_FILE.is_file():
            probes.append(("cointos-messenger", f"{DEFAULT_MESSENGER_URL.rstrip('/')}/health", None))
        for name, url, tok in probes:
            ok, info = probe_http(url, tok, timeout=5.0)
            if ok and name == "cointos":
                ok, info = flex_events_pipeline(DEFAULT_EVENTS_URL, ev_tok, timeout=5.0)
            if ok:
                self._unresponsive_since.pop(name, None)
            else:
                if self.maintenance_window("service.unresponsive", name):
                    # Approved maintenance covers this service. systemd may already
                    # report it active while it is still warming up after the stop, so
                    # discard downtime accumulated inside the window instead of
                    # alerting as soon as the unit leaves the inactive state.
                    self._unresponsive_since[name] = now
                    continue
                since = self._unresponsive_since.setdefault(name, now)
                elapsed = now - since
                if elapsed >= self.unresponsive_seconds:
                    details: dict[str, Any] = {
                        "url": url,
                        "elapsed_seconds": round(elapsed, 1),
                        "error": info,
                    }
                    if name == inf_target:
                        details.update(collect_halogen_stall_evidence(url, include_control=inf_is_halogen))
                    ev = self.emit(
                        "service.unresponsive",
                        name,
                        "critical",
                        f"{name} unresponsive or pipeline flex failed for {int(elapsed)}s ({info})",
                        details,
                    )
                    if ev:
                        emitted.append(ev)

        # 1b. Wedged (D-state) process detection
        for target, substrs in (
            ("cointos", ("cointos-service serve",)),
            ("cointos-scheduler", ("cointos-scheduler serve",)),
            (inf_target, inf_procs),
        ):
            wedged = []
            for substr in substrs:
                wedged.extend(p for p in find_process_state(substr) if p[1] == "D")
            if wedged:
                since = self._wedged_since.setdefault(target, now)
                elapsed = now - since
                if elapsed >= self.unresponsive_seconds:
                    ev = self.emit(
                        "service.wedged",
                        target,
                        "critical",
                        f"{target} (pid {wedged[0][0]}) wedged in D-state for {int(elapsed)}s",
                        {"pid": wedged[0][0], "comm": wedged[0][2], "elapsed_seconds": round(elapsed, 1)},
                    )
                    if ev:
                        emitted.append(ev)
            else:
                self._wedged_since.pop(target, None)

        # 1c. Stuck deliveries, hanging runtime requests, and broken runtime SSE push
        if self.maintenance_window("pipeline.delivery_stuck", "cointos"):
            # An approved window may stop or restart the runtime, so delivery
            # attempts fail with connection errors and rows queue until it returns.
            # That backlog is expected collateral of the window, not a stuck
            # pipeline; start a fresh observation clock once the window ends.
            self._stuck_delivery_since.clear()
            stuck = []
        else:
            stuck = check_stuck_deliveries(self.events_db)
        stuck_ids = {d["id"] for d in stuck}
        for old_id in list(self._stuck_delivery_since):
            if old_id not in stuck_ids:
                self._stuck_delivery_since.pop(old_id, None)
        long_stuck = []
        for d in stuck:
            since = self._stuck_delivery_since.setdefault(d["id"], now)
            if (now - since) >= 180.0:
                long_stuck.append({**d, "stuck_seconds": round(now - since, 1)})
        if long_stuck:
            ev = self.emit(
                "pipeline.delivery_stuck",
                "cointos",
                "high",
                f"{len(long_stuck)} delivery(ies) stuck >= 3 min (e.g. {long_stuck[0]['target']} {long_stuck[0]['status']})",
                {"count": len(long_stuck), "sample": long_stuck[:5]},
            )
            if ev:
                emitted.append(ev)

        runtime_token = _read_token(DEFAULT_RUNTIME_TOKEN_FILE)
        telemetry = fetch_runtime_telemetry(DEFAULT_RUNTIME_URL, runtime_token)
        scheduler_started_at = find_scheduler_started_at(self.runtime_db)
        hanging = check_hanging_requests(
            self.runtime_db, max_age_seconds=300.0, now=now, scheduler_started_at=scheduler_started_at,
            instance_activity=telemetry_instance_activity(telemetry),
        )
        if hanging:
            ev = self.emit(
                "pipeline.request_hanging",
                "cointos-scheduler",
                "high",
                f"{len(hanging)} runtime request(s) hanging >= 5 min (e.g. {hanging[0]['instance']} {hanging[0]['state']} for {int(hanging[0]['age_seconds'])}s)",
                {"count": len(hanging), "sample": hanging[:5]},
            )
            if ev:
                emitted.append(ev)

        stalled = check_stalled_inference(
            DEFAULT_RUNTIME_URL, runtime_token, stall_seconds=180.0, now=now,
            runtime_db=self.runtime_db,
            last_idle=self._last_idle_telemetry_at,
            telemetry=telemetry,
        )
        if stalled:
            ev = self.emit(
                "pipeline.inference_stalled",
                "cointos-scheduler",
                "high",
                f"{len(stalled)} active instance(s) stalled >= 3 min with no token progress (e.g. {stalled[0]['instance']} stale {int(stalled[0]['stale_seconds'])}s)",
                {"count": len(stalled), "sample": stalled[:5]},
            )
            if ev:
                emitted.append(ev)

        push_ok, push_info = check_runtime_push_status(self.events_db)
        if push_ok:
            self._push_broken_since = None
        else:
            if self._push_broken_since is None:
                self._push_broken_since = now
            elif (now - self._push_broken_since) >= 120.0:
                ev = self.emit(
                    "pipeline.push_broken",
                    "cointos",
                    "high",
                    f"cointos runtime_push SSE failing for {int(now - self._push_broken_since)}s ({push_info})",
                    {"error": push_info, "elapsed_seconds": round(now - self._push_broken_since, 1)},
                )
                if ev:
                    emitted.append(ev)

        # 1d. Sustained runtime push-cursor lag / unprocessed exhaustion
        ev = self.check_push_lag_now(now=now)
        if ev:
            emitted.append(ev)

        # 2. Memory & swap thresholds
        for target, substr, limit_mb in (
            ("cointos", "cointos-service serve", self.events_rss_mb),
            ("cointos-scheduler", "cointos-scheduler serve", self.runtime_rss_mb),
        ):
            for pid, rss_mb, comm in find_process_rss_mb(substr):
                if rss_mb > limit_mb:
                    ev = self.emit(
                        "memory.high",
                        target,
                        "high",
                        f"{target} (pid {pid}) RSS {rss_mb:.0f} MiB exceeds {limit_mb:.0f} MiB limit",
                        {"pid": pid, "comm": comm, "rss_mib": round(rss_mb, 1), "limit_mib": limit_mb},
                    )
                    if ev:
                        emitted.append(ev)

        mem = read_meminfo()
        avail_gb = (mem["MemAvailable"] / (1024 * 1024)) if "MemAvailable" in mem else None
        if mem.get("SwapTotal", 0) > 0:
            swap_used = mem["SwapTotal"] - mem.get("SwapFree", 0)
            swap_pct = (swap_used / mem["SwapTotal"]) * 100.0
            # Cold pages parked in a small swapfile with plentiful MemAvailable are benign;
            # alert on swap pressure only when RAM headroom is also constrained or swap is near exhaustion.
            # `swap_alert_mem_avail_gb` mirrors `min_mem_avail_gb` because the served engine now
            # permanently holds its weights and checkpoint cache, leaving roughly 13-13.5 GiB
            # MemAvailable in normal operation (about 15 GiB before browser memory grew). A fixed 32 GiB gate was always true at that baseline, so the 80-95%
            # band re-fired every cooldown on parked desktop swap alone. The 95% band below stays
            # unconditional, and host-ram still reports the critical floor independently.
            ram_constrained = avail_gb is None or avail_gb < self.swap_alert_mem_avail_gb
            if swap_pct >= self.swap_pct_limit and (ram_constrained or swap_pct >= self.swap_critical_pct):
                details = {
                    "swap_used_gib": round(swap_used / 1024**2, 2),
                    "swap_total_gib": round(mem["SwapTotal"] / 1024**2, 2),
                    "swap_pct": round(swap_pct, 1),
                }
                if avail_gb is not None:
                    details["mem_available_gib"] = round(avail_gb, 2)
                vmstat = read_pressure_vmstat()
                for key in ("pswpin", "pswpout", "oom_kill"):
                    if key in vmstat:
                        details[key] = vmstat[key]
                try:
                    psi_txt = Path("/proc/pressure/memory").read_text(encoding="ascii").strip()
                    if psi_txt:
                        details["mem_psi"] = " | ".join(psi_txt.splitlines())
                except OSError:
                    pass
                ev = self.emit(
                    "memory.high",
                    "host-swap",
                    "high",
                    f"Host swap {swap_pct:.0f}% full ({swap_used / 1024**2:.1f}/{mem['SwapTotal'] / 1024**2:.1f} GiB)",
                    details,
                )
                if ev:
                    emitted.append(ev)
        if avail_gb is not None:
            if avail_gb < self.min_mem_avail_gb:
                ev = self.emit(
                    "memory.high",
                    "host-ram",
                    "critical",
                    f"Host MemAvailable dropped to {avail_gb:.1f} GiB (< {self.min_mem_avail_gb:.0f} GiB)",
                    {"mem_available_gib": round(avail_gb, 2), "limit_gib": self.min_mem_avail_gb},
                )
                if ev:
                    emitted.append(ev)

        # 2b. Root-filesystem headroom: a model pull or log growth must not fill the disk silently.
        disk = read_disk_usage("/")
        if disk is not None and disk["free_gib"] < self.min_disk_free_gb:
            severity = "critical" if disk["free_gib"] < self.disk_critical_free_gb else "high"
            ev = self.emit(
                "storage.high",
                "host-disk",
                severity,
                f"Root filesystem {disk['free_gib']:.1f} GiB free ({disk['used_pct']:.1f}% used of {disk['total_gib']:.1f} GiB)",
                {
                    "path": disk["path"],
                    "free_gib": round(disk["free_gib"], 2),
                    "total_gib": round(disk["total_gib"], 2),
                    "used_pct": round(disk["used_pct"], 1),
                    "limit_gib": self.min_disk_free_gb,
                },
            )
            if ev:
                emitted.append(ev)

        # 3. Big KV-cache misses on local inference
        emitted.extend(self.check_kv_misses_now())

        return emitted

    def check_kv_misses_now(self) -> list[dict]:
        emitted: list[dict] = []
        _, _, inf_procs, _ = resolve_local_inference_probe(
            scheduler_config=self.scheduler_config,
            cointos_config=self.cointos_config,
            fallback_url=DEFAULT_HALOGEN_URL,
        )
        engine_started_at = find_process_started_at(inf_procs)
        new_rowid, misses = check_kv_cache_misses(
            self.runtime_db,
            int(self._state.get("metrics_rowid", 0)),
            engine_started_at=engine_started_at,
        )
        if new_rowid != self._state.get("metrics_rowid", 0):
            with self._lock:
                self._state["metrics_rowid"] = new_rowid
                self._save_state()
        # Keep token-based detection separate from the policy to wake a responder.
        # Metrics retain brief/untimed misses, and the watermark consumes them so
        # they cannot be replayed as new observations after a restart.
        misses = [miss for miss in misses
                  if isinstance(seconds := miss.get("first_output_seconds"), (int, float))
                  and math.isfinite(seconds) and seconds > KV_MISS_MIN_FIRST_OUTPUT_SECONDS]
        if misses:
            worst = max(misses, key=lambda m: m["uncached_tokens"])
            ev = self.emit(
                "inference.kv_cache_miss",
                worst.get("backend") or "local",
                "high",
                f"Slow local KV-cache miss on {worst.get('backend')}: {worst['first_output_seconds']:.1f}s to first output, {worst['uncached_tokens']} uncached / {worst['prompt_tokens']} prompt tokens (reuse {worst['cache_reuse_ratio']*100:.1f}%)",
                {"worst": worst, "count": len(misses)},
            )
            if ev:
                emitted.append(ev)
        return emitted

    def watch_memory_psi(self) -> None:
        """Watch PSI POLLPRI and preserve bounded kernel evidence before diagnosis starts."""
        psi_path = "/proc/pressure/memory"
        if not os.path.exists(psi_path):
            return
        window_s = PSI_WINDOW_US / 1_000_000.0
        while not STOP_EVENT.is_set():
            fd = -1
            try:
                try:
                    last_total = parse_psi_some_total(Path(psi_path).read_text(encoding="utf-8"))
                except OSError:
                    last_total = None
                fd = os.open(psi_path, os.O_RDWR | os.O_NONBLOCK)
                os.write(fd, f"some {PSI_STALL_THRESHOLD_US} {PSI_WINDOW_US}\x00".encode("ascii"))
                poller = select.poll()
                poller.register(fd, select.POLLPRI)
                prev_baseline = None
                while not STOP_EVENT.is_set():
                    # Refresh immediately before waiting so an alert has a recent
                    # baseline rather than boot totals or post-recovery guesses.
                    # Capture fast single-file zone/buddy baselines before slower
                    # process scanning so an immediate POLLPRI wakeup still brackets
                    # the baseline window. Retain the immediately preceding poll's
                    # baseline so a stall straddling the 2s poll timeout does not
                    # collapse evidence into a short post-stall tail, and refresh
                    # last_total on idle polls so stall_delta_ms reflects this
                    # window rather than hours of prior sub-threshold stalls.
                    vm_before = read_pressure_vmstat()
                    vm_started = time.monotonic()
                    zones_before = read_pressure_zones()
                    buddy_before = read_pressure_buddyinfo()
                    io_before = read_process_io()
                    io_started = time.monotonic()
                    curr_baseline = (
                        vm_before, vm_started, zones_before, buddy_before,
                        io_before, io_started, last_total,
                    )
                    ready = poller.poll(2000)
                    if not ready:
                        prev_baseline = curr_baseline
                        try:
                            cur_idle = parse_psi_some_total(Path(psi_path).read_text(encoding="utf-8"))
                            if cur_idle is not None:
                                last_total = cur_idle
                        except OSError:
                            pass
                        continue
                    for _rfd, ev_mask in ready:
                        if ev_mask & select.POLLPRI:
                            try:
                                psi_txt = Path(psi_path).read_text(encoding="utf-8").strip()
                            except OSError:
                                psi_txt = ""
                            baseline = curr_baseline
                            if prev_baseline is not None:
                                now_mono = time.monotonic()
                                if (
                                    (now_mono - vm_started) < window_s
                                    and (now_mono - prev_baseline[1]) <= (window_s * 3.0)
                                ):
                                    baseline = prev_baseline
                            (
                                base_vm, base_vm_started, base_zones, base_buddy,
                                base_io, base_io_started, base_psi_total,
                            ) = baseline
                            triggered, last_total, delta_us = check_psi_stall_delta(base_psi_total, psi_txt)
                            prev_baseline = None
                            if not triggered:
                                LOG.debug(
                                    "Ignoring spurious PSI POLLPRI (delta=%sus < %sus).",
                                    delta_us,
                                    PSI_STALL_THRESHOLD_US,
                                )
                                continue
                            zones_after = read_pressure_zones()
                            buddy_after = read_pressure_buddyinfo()
                            mem = read_meminfo()
                            avail_gb = round(mem["MemAvailable"] / (1024 * 1024), 2) if "MemAvailable" in mem else None
                            swap_used_gb = round((mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) / (1024 * 1024), 2)
                            details = {"psi": psi_txt, "mem_available_gib": avail_gb, "swap_used_gib": swap_used_gb}
                            for key, field in (
                                ("AnonPages", "anon_pages_gib"),
                                ("Cached", "cached_gib"),
                                ("GPUActive", "gpu_active_gib"),
                            ):
                                if key in mem:
                                    details[field] = round(mem[key] / (1024 * 1024), 2)
                            details["zone_watermarks"] = {
                                "before": base_zones, "after": zones_after,
                            }
                            details["buddyinfo"] = {
                                "before": base_buddy, "after": buddy_after,
                            }
                            if delta_us is not None:
                                details["stall_delta_ms"] = round(delta_us / 1000.0, 1)
                            vm_after = read_pressure_vmstat()
                            details.update(pressure_vmstat_evidence(
                                base_vm, vm_after, time.monotonic() - base_vm_started,
                            ))
                            io_after = read_process_io()
                            details.update(process_io_evidence(
                                base_io, io_after, time.monotonic() - base_io_started,
                            ))
                            details["kfd_memory"] = read_halogen_kfd_snapshot()
                            self.emit(
                                "memory.pressure",
                                "host-ram",
                                "high",
                                f"Real-time kernel memory stall (PSI >= 500ms/2s; MemAvailable={avail_gb} GiB, SwapUsed={swap_used_gb} GiB)",
                                details,
                            )
            except Exception as exc:
                LOG.debug("PSI memory watcher unavailable or exited (%s).", exc)
                STOP_EVENT.wait(30.0)
            finally:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def _open_tool_call_running(self, owner: str) -> bool:
        """True when the owner's worker is inside a tool call bounded by its own timeout."""
        now = time.time()
        try:
            conn = sqlite3.connect(f"file:{self.runtime_db}?mode=ro", uri=True, timeout=5)
            try:
                call = _open_tool_call(conn, owner, since=now - 900.0, until=now)
            finally:
                conn.close()
        except Exception:
            return False
        if call is None:
            return False
        started_at, timeout = call
        return timeout is not None and (now - started_at) < timeout

    def handle_runtime_event(self, payload: dict) -> None:
        """Consume content-free failure facts even when no input is running."""
        seq = payload.get("seq")
        if type(seq) is not int or seq <= int(self._state.get("runtime_cursor", 0)):
            return
        kind = payload.get("kind")
        owner = str(payload.get("owner", "unknown"))
        if kind == "request.complete":
            self.check_kv_misses_now()
        if kind in {"request.complete", "daemon.ready", "instance.configuration_restored"}:
            with self._lock:
                counts = getattr(self, "_retry_counts", None)
                if isinstance(counts, dict):
                    for key in [k for k in counts if k[0] == owner]:
                        counts.pop(key, None)
        if kind in RUNTIME_ERROR_KINDS:
            data = payload.get("data") or {}
            if not isinstance(data, dict):data = {}
            raw_reason = data.get("reason")
            if isinstance(raw_reason, str) and raw_reason.strip():
                reason = raw_reason.strip()[:64]
            else:
                reason = kind
            if kind == "request.interrupted" and reason in {"interrupted", "worker-restart", "backend-configuration"}:
                # Deliberate cancellation (session revert or operator stop) is
                # retained work, not an inference failure: the worker owns
                # resume, and a real wedge still surfaces as inference.stalled
                # or request.failed. A worker-restart marker is the same kind of
                # burst: one scheduler or worker start interrupts every running
                # delivery of an instance at once. A backend-configuration
                # refresh likewise stops the old runner and marks every running
                # delivery interrupted at once when the backend edit is applied;
                # an actual backend fault is reported separately as
                # instance.configuration_error. Counting those per delivery
                # would trip the retry-loop cap on a single planned restart or
                # backend edit, and an actual worker crash already surfaces as
                # daemon.died and daemon.failed.
                LOG.info("Ignoring %s interruption for %s.", reason, owner)
                with self._lock:
                    self._state["runtime_cursor"] = seq
                    self._save_state()
                return
            # Non-retryable errors wake diagnostics immediately (threshold 1).
            # Retryable loops have a more generous but bounded threshold so
            # normal transient recovery stays quiet while stuck loops surface.
            is_retryable = (
                (kind == "inference.error" and data.get("transient") is not False)
                or (kind in {"request.interrupted", "daemon.failed", "credential.retry"} and data.get("retrying") is not False)
            )
            if is_retryable:
                reported = next(
                    (data[k] for k in ("failures", "attempts", "attempt")
                     if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool)),
                    None,
                )
                reported_count = int(reported) if reported is not None else 0
                with self._lock:
                    counts = getattr(self, "_retry_counts", None)
                    if not isinstance(counts, dict):
                        counts = {}
                        self._retry_counts = counts
                    key = (owner, kind)
                    if reported is not None and reported_count <= 1:
                        # The worker's own attempt counter restarted, so this
                        # failure opens a new retry sequence and the earlier
                        # burst already recovered: a long turn can contain
                        # several unrelated blips (a deploy, then an engine
                        # reload) with successful inference between them.
                        # Carrying the stale tally forward would turn those
                        # into a false stuck-loop alert for an execution that
                        # is making continuous progress.
                        count = 1
                    else:
                        count = max(counts.get(key, 0) + 1, reported_count)
                    counts[key] = count
                if count < RETRYABLE_LOOP_ALERT_THRESHOLD:
                    with self._lock:
                        self._state["runtime_cursor"] = seq
                        self._save_state()
                    return
                if kind == "inference.error" and inference_engine_cold_starting(
                    scheduler_config=self.scheduler_config,
                    cointos_config=self.cointos_config,
                ):
                    LOG.info("Holding retryable inference.error alert for %s during local engine cold start.", owner)
                    with self._lock:
                        self._state["runtime_cursor"] = seq
                        self._save_state()
                    return
            # The worker watchdog cannot see that a long declared tool call is
            # still executing; treat its bounded silence as activity, not a wedge.
            suppress_tool_call = (
                kind == "inference.stalled"
                and reason == "no_native_progress"
                and self._open_tool_call_running(owner)
            )
            # The worker watchdog also cannot see that the shared single-slot
            # local engine is mid-turn for another owner. A queued ephemeral
            # job's silence there is lottery/queue latency, not a wedge; the
            # engine later serves it and it progresses. Keep alerting when the
            # engine is not serving anyone, which is the actual freeze shape.
            suppress_queued = (
                kind == "inference.stalled"
                and reason == "no_native_progress"
                and not suppress_tool_call
                and engine_busy_for_another_owner(
                    DEFAULT_RUNTIME_URL, _read_token(DEFAULT_RUNTIME_TOKEN_FILE), owner)
            )
            if kind == "request.failed" and data.get("retrying") is False:
                # The final worker decision after bounded recovery/fallback.
                # Do not send a canned Telegram template: the operator accepts
                # only agent-written reports, and the diagnostic responder
                # below already receives this as an inference.failure event.
                LOG.info("Terminal request failure for %s (%s, backend=%s); "
                         "deferring notification to the diagnostic responder.",
                         owner, reason, data.get('backend', 'unknown'))
            # One terminal failure publishes several lifecycle facts (native.error,
            # inference.failed, context.exhausted). Alert once per instance+reason
            # so a single exhaustion does not spawn several diagnostic agents.
            failure_key = f"{owner}:{reason}"
            now = time.time()
            with self._lock:
                seen = self._state.get("runtime_failures") or {}
                if not isinstance(seen, dict):seen = {}
                cutoff = now - RUNTIME_FAILURE_SUPPRESS_SECONDS
                seen = {str(k): float(v) for k, v in seen.items() if isinstance(v, (int, float)) and float(v) >= cutoff}
                duplicate = failure_key in seen
                if not duplicate:
                    seen[failure_key] = now
                self._state["runtime_failures"] = seen
            if suppress_tool_call:
                LOG.info("Suppressed inference.stalled alert for %s: declared tool call still running.", owner)
            elif suppress_queued:
                LOG.info("Suppressed inference.stalled alert for %s: queued behind an active local engine turn.", owner)
            elif duplicate:
                LOG.info("Suppressed duplicate runtime failure alert for %s within %.0fs.",
                         failure_key, RUNTIME_FAILURE_SUPPRESS_SECONDS)
            else:
                self.emit("inference.failure", owner, SEVERITY_HIGH,
                          f"Native execution needs recovery ({kind}, {reason})",
                          {"runtime_revision": seq, "kind": kind, "reason": reason,
                           **({'backend':data['backend']} if data.get('backend') else {}),
                           **({k:data[k] for k in ('failures','attempts','limit') if type(data.get(k)) is int})})
        # Persist only after handling: a failed dispatch is replayed on reconnect.
        with self._lock:
            self._state["runtime_cursor"] = seq
            self._save_state()

    def watch_runtime_sse(self) -> None:
        """Replay durable scheduler lifecycle facts through the supported SSE API."""
        while not STOP_EVENT.is_set():
            tok = _read_token(DEFAULT_RUNTIME_TOKEN_FILE)
            if not tok:
                STOP_EVENT.wait(15.0)
                continue
            try:
                if "runtime_cursor" not in self._state:
                    with sqlite3.connect(f"file:{self.runtime_db}?mode=ro", uri=True, timeout=5) as db:
                        cursor = int(db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0])
                    with self._lock:
                        self._state["runtime_cursor"] = cursor
                        self._save_state()
                after = int(self._state.get("runtime_cursor", 0))
                req = urllib.request.Request(
                    f"{DEFAULT_RUNTIME_URL.rstrip('/')}/events?follow=1&channel=lifecycle&after={after}",
                    headers={"Authorization": f"Bearer {tok}", "Accept": "text/event-stream"},
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    for raw_line in resp:
                        if STOP_EVENT.is_set():
                            break
                        if raw_line.startswith(b"data:"):
                            try:
                                payload = json.loads(raw_line[5:].decode("utf-8"))
                            except ValueError:
                                continue
                            if isinstance(payload, dict):
                                self.handle_runtime_event(payload)
            except Exception as error:
                LOG.warning("Runtime lifecycle follower reconnecting (%s).", type(error).__name__)
                STOP_EVENT.wait(5.0)

    def watch_journal(self) -> None:
        """Event-driven real-time journalctl follower (0% idle CPU)."""
        while not STOP_EVENT.is_set():
            proc = None
            try:
                proc = subprocess.Popen(
                    ["journalctl", "-f", "-n", "0", "-o", "short", "--no-pager"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    if STOP_EVENT.is_set():
                        break
                    matched = match_journal_line(line)
                    if matched is not None:
                        ev_type, target, severity = matched
                        details: dict[str, Any] = {"journal_line": line.strip()[:500]}
                        if target == "halogen" and ev_type in _JOURNAL_HALOGEN_EVIDENCE_EVENTS:
                            details.update(collect_halogen_stall_evidence(DEFAULT_HALOGEN_URL))
                        self.emit(
                            ev_type,
                            target,
                            severity,
                            f"{target}: {line.strip()[:220]}",
                            details,
                        )
            except Exception as exc:
                LOG.warning("journalctl watcher error: %s", exc)
            finally:
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
            STOP_EVENT.wait(5.0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent CointOS health sidecar event stream.")
    parser.add_argument("--interval", type=float, default=60.0, help="Sparse probe interval in seconds (default: 60)")
    parser.add_argument("--cooldown", type=float, default=300.0, help="Per-alert cooldown in seconds for non-critical outage alerts (default: 300; advisory alerts floor at 900; critical alerts bypass cooldowns)")
    parser.add_argument("--spawn-cooldown", type=float, default=120.0, help="Global minimum seconds between non-critical diagnostic agent spawns (default: 120; critical alerts bypass it)")
    parser.add_argument("--once", action="store_true", help="Run a single probe pass and exit")
    parser.add_argument("--dry-run", action="store_true", help="Log alerts without launching a diagnostic agent")
    parser.add_argument("--notify-telegram", metavar="TEXT", help="Send a concise alert via configured messenger and exit")
    parser.add_argument("--run-diagnostic", metavar="EVENT", help="Run a diagnostic with first-response router fallback")
    parser.add_argument("--diagnostic-prompt", help="Diagnostic task text")
    parser.add_argument("--reply", metavar="TEXT", help="Reply to a retained diagnostic conversation")
    parser.add_argument("--incident", help="Incident ID for --reply (default: most recent)")
    parser.add_argument("--list-conversations", action="store_true", help="List replyable health incidents")
    parser.add_argument("--preferred-model", help="Preferred routed diagnostic backend")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.list_conversations:
        for record in diagnostic_sessions():
            print(f"{record['incident']}  {record['model']}  {record.get('summary', '')}")
        return
    if args.reply:
        try:
            raise SystemExit(reply_diagnostic(args.reply, args.incident))
        except ValueError as exc:
            parser.error(str(exc))
    if args.notify_telegram:
        res = send_telegram(args.notify_telegram)
        print(json.dumps({"ok": bool(res.get("ok"))}))
        return
    if args.run_diagnostic:
        if not (args.preferred_model or DEFAULT_DIAG_MODEL):
            LOG.warning(
                "CointOS health sidecar diagnostic skipped: no diagnostic_model configured in %s or COINTOS_HEALTH_MODEL.",
                DEFAULT_CONFIG_FILE,
            )
            raise SystemExit(0)
        raise SystemExit(run_diagnostic(json.loads(args.run_diagnostic), args.diagnostic_prompt, args.preferred_model))

    if not DEFAULT_DIAG_MODEL and not args.once and not args.dry_run:
        LOG.warning(
            "CointOS health sidecar disabled: no diagnostic_model configured in %s or COINTOS_HEALTH_MODEL.",
            DEFAULT_CONFIG_FILE,
        )
        return

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    sidecar = HealthSidecar(
        cooldown_seconds=args.cooldown,
        global_spawn_cooldown_seconds=args.spawn_cooldown,
        dry_run=args.dry_run,
    )
    if args.once:
        events = sidecar.run_probes()
        print(json.dumps({"emitted": len(events), "events": events}, indent=2))
        return

    LOG.info("Starting CointOS health sidecar (interval=%.0fs, cooldown=%.0fs, log=%s).",
             args.interval, args.cooldown, sidecar.events_log)
    from .health_telegram import watch as watch_health_telegram
    for target_fn in (sidecar.watch_journal, sidecar.watch_memory_psi, sidecar.watch_runtime_sse, watch_health_telegram):
        threading.Thread(target=target_fn, daemon=True).start()

    while not STOP_EVENT.is_set():
        try:
            sidecar.run_probes()
        except Exception as exc:
            LOG.exception("Health probe error: %s", exc)
        STOP_EVENT.wait(args.interval)

    LOG.info("CointOS health sidecar stopped.")


if __name__ == "__main__":
    main()
