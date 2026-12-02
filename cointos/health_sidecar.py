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
import hashlib
import json
import logging
import os
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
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
DEFAULT_HALOGEN_URL = os.environ.get("COINTOS_HALOGEN_URL", str(_CFG.get("halogen_url") or "http://127.0.0.1:8731/health"))
DEFAULT_MESSENGER_URL = os.environ.get("COINTOS_MESSENGER_URL", str(_CFG.get("messenger_url") or "http://127.0.0.1:4225"))
DEFAULT_MESSENGER_TOKEN_FILE = HOME / ".local/state/cointos-messenger/token"
DEFAULT_BOT = os.environ.get("COINTOS_HEALTH_BOT", str(_CFG.get("bot") or "default"))
DEFAULT_OPENCODE_BIN = os.environ.get("COINTOS_OPENCODE_BIN", str(HOME / ".local/bin/opencode"))
DEFAULT_DIAG_MODEL = os.environ.get("COINTOS_HEALTH_MODEL", str(_CFG.get("diagnostic_model") or "github-copilot/gemini-4-neon"))

HEALTH_STREAM = "system.health"
PROBE_STREAM = "system.health.probe"
PSI_STALL_THRESHOLD_US = 500_000
PSI_WINDOW_US = 2_000_000

JOURNAL_RULES: list[tuple[str, str, str, re.Pattern[str]]] = [
    (
        "inference.model_reloaded",
        "halogen",
        "critical",
        re.compile(r"(container died .*halogen|halogen: stop requested|halogen: engine listening after|checkpoint: pinned )", re.IGNORECASE),
    ),
    (
        "inference.compaction_storm",
        "halogen",
        "high",
        re.compile(r"(halogen: the engine has not answered PING|compact_stall \+[0-9]{2,}|Out of memory: Killed process|oom_kill|cointos watchdog: RSS)", re.IGNORECASE),
    ),
]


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


def read_meminfo() -> dict[str, int]:
    """Return MemTotal, MemAvailable, SwapTotal, SwapFree in KiB."""
    out: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                out[parts[0].rstrip(":")] = int(parts[1])
    except OSError:
        pass
    return out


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
    """Return [(pid, state_char, comm)] for matching processes (e.g. 'D' = uninterruptible sleep)."""
    results: list[tuple[int, str, str]] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_text(encoding="utf-8", errors="replace").replace("\0", " ")
            if match_substr not in cmd:
                continue
            stat_txt = (entry / "stat").read_text(encoding="utf-8")
            rparen = stat_txt.rfind(")")
            state_char = stat_txt[rparen + 2:rparen + 3] if rparen != -1 else "?"
            comm = (entry / "comm").read_text(encoding="utf-8").strip()
            results.append((int(entry.name), state_char, comm))
        except (OSError, IndexError, ValueError):
            continue
    return results


def flex_events_pipeline(events_url: str, token: str | None, timeout: float = 5.0) -> tuple[bool, str]:
    """End-to-end write+read round-trip on subscriberless `system.health.probe` (zero inference)."""
    if not token:
        return True, "no token"
    base = events_url.rstrip("/")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        try:
            urllib.request.urlopen(
                urllib.request.Request(f"{base}/streams", data=json.dumps({"id": PROBE_STREAM}).encode("utf-8"), method="POST", headers=headers),
                timeout=timeout,
            ).read()
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 409):
                return False, f"POST /streams HTTP {exc.code}"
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
        return False, str(exc)[:200]


INTENTIONALLY_HELD_DELIVERY_ERRORS: tuple[str, ...] = (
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


def _recent_inference_chunks_by_instance(
    conn: sqlite3.Connection, *, cutoff: float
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


def check_hanging_requests(runtime_db: Path, *, max_age_seconds: float = 900.0, now: float | None = None) -> list[dict]:
    """Return runtime requests stuck in queued/running without progress for >= max_age_seconds (read-only)."""
    if not runtime_db.is_file():
        return []
    ts_now = time.time() if now is None else now
    hanging: list[dict] = []
    recent_inf_chunks: dict[str, float] | None = None
    try:
        conn = sqlite3.connect(f"file:{runtime_db}?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute(
                "SELECT id, body FROM records WHERE kind='requests' "
                "AND json_extract(body, '$.state') IN ('queued', 'running')"
            ).fetchall()
            for req_id, raw in rows:
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                started = item.get("started_at") or item.get("admitted_at") or item.get("created_at") or item.get("at")
                if not isinstance(started, (int, float)):
                    continue
                started_f = float(started)
                age = ts_now - started_f
                if age < max_age_seconds:
                    continue
                state = item.get("state")
                instance = item.get("instance")
                idle_seconds: float | None = None
                if state == "running" and isinstance(instance, str) and instance:
                    try:
                        # Unary + on +kind forces SQLite to use events_owner(owner, seq)
                        # instead of scanning events_kind across unrelated instances.
                        ev_row = conn.execute(
                            "SELECT at FROM events WHERE owner=? AND +kind IN ('output', 'chunk') "
                            "ORDER BY seq DESC LIMIT 1",
                            (instance,),
                        ).fetchone()
                    except sqlite3.OperationalError:
                        ev_row = None
                    if ev_row and isinstance(ev_row[0], (int, float)) and float(ev_row[0]) >= started_f:
                        idle = ts_now - float(ev_row[0])
                        if idle < max_age_seconds:
                            continue
                        idle_seconds = round(idle, 1)
                    # Check inference-owned `chunk` events (e.g. during compaction or
                    # prefill/decode turns that stream chunks before emitting instance output).
                    if recent_inf_chunks is None:
                        recent_inf_chunks = _recent_inference_chunks_by_instance(
                            conn, cutoff=ts_now - max_age_seconds
                        )
                    chunk_at = recent_inf_chunks.get(instance)
                    if chunk_at is not None and chunk_at >= started_f and (ts_now - chunk_at) < max_age_seconds:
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
                prev_row = conn.execute(
                    "SELECT body FROM records "
                    "WHERE kind='metrics' AND rowid < ? "
                    "AND json_extract(body, '$.instance') = ? "
                    "AND json_extract(body, '$.location') = 'local' "
                    "AND json_extract(body, '$.prompt_tokens') IS NOT NULL "
                    "ORDER BY rowid DESC LIMIT 1",
                    (rowid, instance),
                ).fetchone()
                if prev_row is None:
                    # Brand-new instance's first local turn: expected cold prefill.
                    continue
                try:
                    prev_item = json.loads(prev_row[0])
                except ValueError:
                    continue
                idle_seconds: float | None = None
                cur_ts = item.get("recorded_at")
                prev_ts = prev_item.get("recorded_at")
                if isinstance(cur_ts, (int, float)) and isinstance(prev_ts, (int, float)):
                    idle_seconds = float(cur_ts - prev_ts)
                    if idle_seconds > max_idle_seconds:
                        # Cold episode start after continuation_seconds idle expiry.
                        continue
                prev_prompt = prev_item.get("prompt_tokens")
                if isinstance(prev_prompt, (int, float)) and prev_prompt > 0 and prompt < (prev_prompt * min_shrink_ratio):
                    # Significant prompt shrink indicates compaction or episode reset.
                    continue
                misses.append({
                    "metric_id": rec_id,
                    "instance": instance,
                    "backend": item.get("backend"),
                    "prompt_tokens": int(prompt),
                    "cached_tokens": int(cached or 0),
                    "uncached_tokens": uncached,
                    "cache_reuse_ratio": round(float(ratio), 4),
                    "first_output_seconds": item.get("first_output_seconds"),
                    "prev_prompt_tokens": int(prev_prompt) if isinstance(prev_prompt, (int, float)) else None,
                    "idle_seconds": round(idle_seconds, 1) if idle_seconds is not None else None,
                })
        finally:
            conn.close()
    except Exception as exc:
        LOG.warning("KV cache metric check failed: %s", exc)
    return new_rowid, misses


def build_diag_command(event: dict, prompt: str) -> list[str]:
    """Build the diagnostic Neon command, isolated in its own transient systemd user scope when available.

    `cointos-health-sidecar.service` enforces tight daemon limits (`MemoryMax=128M`, `CPUQuota=15%`).
    Launching `opencode run` in a separate transient user scope prevents diagnostic agents from
    thrashing host swap under the sidecar's 128 MiB cgroup cap or being killed on sidecar restart.
    Bounding swap (`MemorySwapMax=512M`) and runtime (`RuntimeMaxSec=1800`) prevents an orphaned or
    runaway diagnostic child from exhausting host swap and driving system-wide memory PSI stalls.
    """
    base_cmd = [DEFAULT_OPENCODE_BIN, "run", "--model", DEFAULT_DIAG_MODEL, prompt]
    systemd_run = shutil.which("systemd-run")
    if systemd_run and (os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        unit_suffix = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(event.get("id") or int(time.time()))).strip("-")[:48]
        return [
            systemd_run,
            "--user",
            "--scope",
            "--quiet",
            "--collect",
            f"--unit=cointos-health-diag-{unit_suffix}",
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


SIDECAR_ORIENTATION = """This is the persistent private knowledge tree of the independent CointOS Health Sidecar agent.

Your role is to diagnose CointOS and host inference/runtime failures, apply safe reversible fixes in the CointOS repository with tests, and maintain durable operational memory here across incidents (recurring failure signatures, root causes, verified fixes, and known benign thresholds).

Boundaries:
- Never access private personal or work/employer directories.
- Keep all repository work scoped to the CointOS repo and host health diagnostics.
- Notification policy: default is SILENT. Only notify the operator when something genuinely catastrophic/unrecoverable occurs.
"""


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
        swap_alert_mem_avail_gb: float = 32.0,
        min_mem_avail_gb: float = 12.0,
        dry_run: bool = False,
        max_concurrent_agents: int = 2,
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
        self.dry_run = dry_run
        self.max_concurrent_agents = max_concurrent_agents
        self._lock = threading.Lock()
        self._unresponsive_since: dict[str, float] = {}
        self._wedged_since: dict[str, float] = {}
        self._stuck_delivery_since: dict[str, float] = {}
        self._push_broken_since: float | None = None
        self._active_agents: dict[str, subprocess.Popen] = {}
        self._active_units: dict[str, str] = {}
        self._state = self._load_state()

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
        for key in list(self._active_agents):
            proc = self._active_agents[key]
            if proc.poll() is not None:
                LOG.info("Diagnostic Neon for %s exited (rc=%s).", key, proc.returncode)
                self._active_agents.pop(key, None)
                unit = self._active_units.pop(key, None)
                if unit:
                    _stop_diag_scope(unit)

    _ADVISORY_TYPES = frozenset({"inference.kv_cache_miss", "memory.high"})

    def _launch_neon(self, key: str, event: dict) -> bool:
        self._reap_agents()
        now = time.time()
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
        if key in self._active_agents or len(self._active_agents) >= self.max_concurrent_agents:
            LOG.info("Skipping diagnostic spawn for %s (active=%d).", key, len(self._active_agents))
            return False
        if self.dry_run:
            LOG.info("[dry-run] Would launch diagnostic agent for %s: %s", key, event["summary"])
            return False
        notify_cmd = f"{sys.executable} {Path(__file__).resolve()} --notify-telegram"
        prompt = (
            f"CointOS Health Sidecar alert ({event['type']} on {event['target']}, severity={event['severity']}):\n"
            f"{event['summary']}\n\n"
            f"Event details:\n{json.dumps(event['details'], indent=2)}\n\n"
            "Instructions:\n"
            f"1. Your persistent private knowledge tree is `local:` ({self.knowledge_dir}). Check it first for prior incidents/patterns and update it with durable findings.\n"
            f"2. Diagnose the root cause using journalctl, /proc, free -h, and read-only SQLite inspection of CointOS state. CointOS repo path: {REPO_DIR}.\n"
            "3. Never touch private personal or work directories; keep all work scoped to the CointOS repo and host health.\n"
            "A clean systemd stop is not authorization for maintenance. Never suppress an outage because another agent or benchmark stopped a service. Restore availability; do not weaken monitoring to make an alert disappear. Do not stop inference for diagnostics.\n"
            "4. If there is a clear, safe, reversible fix (e.g. unwedging a stuck process or fixing a CointOS code bug with tests), apply it and commit.\n"
            "5. Notification policy — DEFAULT IS SILENT. Do NOT send a notification for routine fixes you handled, self-recovered hiccups, single KV-cache misses, or elevated swap that is not actively wedging the host.\n"
            f"   ONLY notify the operator if something genuinely CATASTROPHIC occurred (a core service remains down/unrecoverable, data corruption/loss risk, repeated OOM/model crashes requiring manual intervention, or an urgent unrecoverable outage) via:\n"
            f"   {notify_cmd} \"<2-3 short lines: what broke + what action is needed>\""
        )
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
        unit = _extract_scope_unit(cmd)
        if unit:
            self._active_units[key] = unit
        self._state["last_spawn_at"] = now
        self._state["last_spawn_type"] = event.get("type", "")
        self._save_state()
        LOG.info("Launched diagnostic agent (pid=%d, log=%s) for %s.", proc.pid, log_path, key)
        return True

    def emit(self, event_type: str, target: str, severity: str, summary: str, details: dict) -> dict | None:
        key = f"{event_type}:{target}"
        now = time.time()
        with self._lock:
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
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with self.events_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, sort_keys=True) + "\n")
            LOG.warning("EMIT %s [%s/%s]: %s", ev_id, event_type, target, summary)
            self._mirror_to_cointos(event)
            launched = self._launch_neon(key, event)
            # Only suppress repeat outage alerts when a diagnostic agent was actually launched
            # (or in dry-run / advisory mode), so skipped outage alerts retry on the next probe.
            if launched or self.dry_run or event_type in self._ADVISORY_TYPES:
                self._state["cooldowns"][key] = now
                self._save_state()
            return event

    def run_probes(self) -> list[dict]:
        emitted: list[dict] = []
        now = time.time()

        # 1. Service responsiveness + end-to-end zero-inference pipeline flex
        ev_tok = _read_token(DEFAULT_EVENTS_TOKEN_FILE)
        probes = [
            ("cointos", f"{DEFAULT_EVENTS_URL.rstrip('/')}/identities", ev_tok),
            ("cointos-scheduler", f"{DEFAULT_RUNTIME_URL.rstrip('/')}/backends", _read_token(DEFAULT_RUNTIME_TOKEN_FILE)),
            ("halogen", DEFAULT_HALOGEN_URL, None),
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
                since = self._unresponsive_since.setdefault(name, now)
                elapsed = now - since
                if elapsed >= self.unresponsive_seconds:
                    ev = self.emit(
                        "service.unresponsive",
                        name,
                        "critical",
                        f"{name} unresponsive or pipeline flex failed for {int(elapsed)}s ({info})",
                        {"url": url, "elapsed_seconds": round(elapsed, 1), "error": info},
                    )
                    if ev:
                        emitted.append(ev)

        # 1b. Wedged (D-state) process detection
        for target, substr in (
            ("cointos", "cointos-service serve"),
            ("cointos-scheduler", "cointos-scheduler serve"),
            ("halogen", "flash_serve"),
        ):
            states = find_process_state(substr)
            wedged = [p for p in states if p[1] == "D"]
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
        stuck = check_stuck_deliveries(DEFAULT_EVENTS_DB)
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

        hanging = check_hanging_requests(DEFAULT_RUNTIME_DB, max_age_seconds=900.0, now=now)
        if hanging:
            ev = self.emit(
                "pipeline.request_hanging",
                "cointos-scheduler",
                "high",
                f"{len(hanging)} runtime request(s) hanging >= 15 min (e.g. {hanging[0]['instance']} {hanging[0]['state']} for {int(hanging[0]['age_seconds'])}s)",
                {"count": len(hanging), "sample": hanging[:5]},
            )
            if ev:
                emitted.append(ev)

        push_ok, push_info = check_runtime_push_status(DEFAULT_EVENTS_DB)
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
            ram_constrained = avail_gb is None or avail_gb < self.swap_alert_mem_avail_gb
            if swap_pct >= self.swap_pct_limit and (ram_constrained or swap_pct >= self.swap_critical_pct):
                details = {
                    "swap_used_gib": round(swap_used / 1024**2, 2),
                    "swap_total_gib": round(mem["SwapTotal"] / 1024**2, 2),
                    "swap_pct": round(swap_pct, 1),
                }
                if avail_gb is not None:
                    details["mem_available_gib"] = round(avail_gb, 2)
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

        # 3. Big KV-cache misses on local inference
        emitted.extend(self.check_kv_misses_now())

        return emitted

    def check_kv_misses_now(self) -> list[dict]:
        emitted: list[dict] = []
        new_rowid, misses = check_kv_cache_misses(DEFAULT_RUNTIME_DB, int(self._state.get("metrics_rowid", 0)))
        if new_rowid != self._state.get("metrics_rowid", 0):
            with self._lock:
                self._state["metrics_rowid"] = new_rowid
                self._save_state()
        if misses:
            worst = max(misses, key=lambda m: m["uncached_tokens"])
            ev = self.emit(
                "inference.kv_cache_miss",
                worst.get("backend") or "local",
                "high",
                f"Big local KV-cache miss on {worst.get('backend')}: {worst['uncached_tokens']} uncached / {worst['prompt_tokens']} prompt tokens (reuse {worst['cache_reuse_ratio']*100:.1f}%)",
                {"worst": worst, "count": len(misses)},
            )
            if ev:
                emitted.append(ev)
        return emitted

    def watch_memory_psi(self) -> None:
        """Real-time kernel memory pressure stall watcher via /proc/pressure/memory POLLPRI (0% idle CPU)."""
        psi_path = "/proc/pressure/memory"
        if not os.path.exists(psi_path):
            return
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
                while not STOP_EVENT.is_set():
                    ready = poller.poll(2000)
                    if not ready:
                        continue
                    for _rfd, ev_mask in ready:
                        if ev_mask & select.POLLPRI:
                            try:
                                psi_txt = Path(psi_path).read_text(encoding="utf-8").strip()
                            except OSError:
                                psi_txt = ""
                            triggered, last_total, delta_us = check_psi_stall_delta(last_total, psi_txt)
                            if not triggered:
                                LOG.debug(
                                    "Ignoring spurious PSI POLLPRI (delta=%sus < %sus).",
                                    delta_us,
                                    PSI_STALL_THRESHOLD_US,
                                )
                                continue
                            mem = read_meminfo()
                            avail_gb = round(mem["MemAvailable"] / (1024 * 1024), 2) if "MemAvailable" in mem else None
                            swap_used_gb = round((mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) / (1024 * 1024), 2)
                            details = {"psi": psi_txt, "mem_available_gib": avail_gb, "swap_used_gib": swap_used_gb}
                            if delta_us is not None:
                                details["stall_delta_ms"] = round(delta_us / 1000.0, 1)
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

    def watch_runtime_sse(self) -> None:
        """Real-time runtime lifecycle SSE follower; checks KV-cache misses immediately on request.complete."""
        while not STOP_EVENT.is_set():
            tok = _read_token(DEFAULT_RUNTIME_TOKEN_FILE)
            if not tok:
                STOP_EVENT.wait(15.0)
                continue
            try:
                req = urllib.request.Request(
                    f"{DEFAULT_RUNTIME_URL.rstrip('/')}/lifecycle/stream?after=latest",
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
                            if isinstance(payload, dict) and payload.get("kind") == "request.complete":
                                self.check_kv_misses_now()
            except Exception:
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
                    for ev_type, target, severity, pattern in JOURNAL_RULES:
                        if pattern.search(line):
                            self.emit(
                                ev_type,
                                target,
                                severity,
                                f"{target}: {line.strip()[:220]}",
                                {"journal_line": line.strip()[:500]},
                            )
                            break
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
    parser.add_argument("--cooldown", type=float, default=300.0, help="Per-alert cooldown in seconds for outage alerts (default: 300; advisory alerts floor at 900)")
    parser.add_argument("--spawn-cooldown", type=float, default=120.0, help="Global minimum seconds between diagnostic agent spawns (default: 120)")
    parser.add_argument("--once", action="store_true", help="Run a single probe pass and exit")
    parser.add_argument("--dry-run", action="store_true", help="Log alerts without launching Neon")
    parser.add_argument("--notify-telegram", metavar="TEXT", help="Send a concise alert via configured messenger and exit")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.notify_telegram:
        res = send_telegram(args.notify_telegram)
        print(json.dumps({"ok": bool(res.get("ok"))}))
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
    for target_fn in (sidecar.watch_journal, sidecar.watch_memory_psi, sidecar.watch_runtime_sse):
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
