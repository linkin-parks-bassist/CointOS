#!/usr/bin/env python3
"""Standalone, rock-solid CointOS core outbound messaging service.

Runs completely independently of agent-events and agent-runtime (stdlib only,
~20 MiB RAM, zero SQLite, no systemd Requires/PartOf). Both agent-events and
the independent health sidecar can POST /send here so alerts still reach the
operator even during major CointOS or inference failures.

Configuration is loaded from ~/.config/cointos/messenger.json (or --config /
COINTOS_MESSENGER_CONFIG), keeping all deployment-specific bot credentials and
chat IDs strictly outside the repository.
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import signal
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = logging.getLogger("cointos-messenger")
HOME = Path.home()
DEFAULT_STATE_DIR = Path(os.environ.get("COINTOS_MESSENGER_STATE_DIR", str(HOME / ".local/state/cointos-messenger")))
DEFAULT_CONFIG_FILE = Path(os.environ.get("COINTOS_MESSENGER_CONFIG", str(HOME / ".config/cointos/messenger.json")))
DEFAULT_PORT = int(os.environ.get("COINTOS_MESSENGER_PORT", "4225"))


def load_config(path: Path = DEFAULT_CONFIG_FILE) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_bot_envs(config: dict) -> dict[str, Path]:
    bots = config.get("bots") or {}
    out: dict[str, Path] = {}
    if isinstance(bots, dict):
        for name, raw_path in bots.items():
            if isinstance(name, str) and isinstance(raw_path, str) and raw_path.strip():
                out[name] = Path(raw_path).expanduser()
    default_bot = config.get("default_bot")
    if isinstance(default_bot, str) and default_bot in out:
        out["default"] = out[default_bot]
    elif out and "default" not in out:
        out["default"] = next(iter(out.values()))
    return out


def resolve_fallback_token_files(config: dict) -> list[Path]:
    raw = config.get("fallback_token_files") or []
    return [Path(p).expanduser() for p in raw if isinstance(p, str) and p.strip()]


def ensure_token(state_dir: Path) -> str:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    tok_file = state_dir / "token"
    if tok_file.is_file():
        val = tok_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    val = secrets.token_urlsafe(32)
    fd = os.open(tok_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(val + "\n")
    return val


def load_bot_token(bot: str, bot_envs: dict[str, Path] | None = None) -> str:
    envs = bot_envs or {}
    env_file = envs.get(bot) or envs.get("default")
    if not env_file or not env_file.is_file():
        raise ValueError(f"unknown or unconfigured bot: {bot}")
    values: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    token = values.get("AGENT_TELEGRAM_BOT_TOKEN")
    if not token:
        raise ValueError(f"AGENT_TELEGRAM_BOT_TOKEN missing in {env_file}")
    return token


def telegram_send_chunks(bot_token: str, chat_id: int, text: str, timeout: float = 15.0) -> list[dict]:
    receipts: list[dict] = []
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
    for chunk in chunks:
        payload = json.dumps({"chat_id": chat_id, "text": chunk}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            receipts.append(json.loads(resp.read().decode("utf-8")))
    return receipts


class MessengerCore:
    def __init__(
        self,
        *,
        state_dir: Path = DEFAULT_STATE_DIR,
        bot_envs: dict[str, Path] | None = None,
        default_chat_id: int | None = None,
        fallback_token_files: list[Path] | None = None,
        dedup_window_seconds: float = 10.0,
        sender=telegram_send_chunks,
    ) -> None:
        self.state_dir = state_dir
        self.spool_path = state_dir / "spool.jsonl"
        self.bot_envs = bot_envs or {}
        self.default_chat_id = default_chat_id
        self.fallback_token_files = fallback_token_files or []
        self.dedup_window_seconds = dedup_window_seconds
        self._sender = sender
        self._token = ensure_token(state_dir)
        self._lock = threading.Lock()
        self._seen_ids: OrderedDict[str, dict] = OrderedDict()
        self._recent_exact: OrderedDict[tuple[str, int, str], float] = OrderedDict()
        self._spool_wake = threading.Event()
        self._stop = threading.Event()
        self.stats = {"sent": 0, "deduped": 0, "failed": 0, "spooled": 0}

    def authorized(self, header: str | None) -> bool:
        if not header or not header.startswith("Bearer "):
            return False
        presented = header[7:].strip()
        if not presented:
            return False
        if hmac.compare_digest(presented, self._token):
            return True
        for path in self.fallback_token_files:
            try:
                tok = path.read_text(encoding="utf-8").strip()
                if tok and hmac.compare_digest(presented, tok):
                    return True
            except OSError:
                continue
        return False

    def health(self) -> dict:
        configured = sorted(k for k, p in self.bot_envs.items() if k != "default" and p.is_file())
        queued = 0
        if self.spool_path.is_file():
            try:
                queued = sum(1 for ln in self.spool_path.read_text(encoding="utf-8").splitlines() if ln.strip())
            except OSError:
                pass
        with self._lock:
            return {"ok": True, "bots": configured, "queued": queued, **self.stats}

    def _append_spool(self, item: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.spool_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(item, sort_keys=True) + "\n")
        self._spool_wake.set()

    def send(self, body: dict) -> dict:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        bot = str(body.get("bot") or "default").strip()
        sender_label = body.get("sender")
        if isinstance(sender_label, str) and sender_label.strip():
            prefix = f"[{sender_label.strip()}]"
            if not text.lstrip().startswith(prefix):
                text = f"{prefix} {text}"
        raw_chat = body.get("chat_id") if body.get("chat_id") is not None else self.default_chat_id
        if raw_chat is None:
            raise ValueError("chat_id is required when no default_chat_id is configured")
        chat_id = int(raw_chat)
        idem_id = body.get("id")
        if idem_id is not None and (not isinstance(idem_id, str) or not idem_id.strip()):
            raise ValueError("id must be a non-empty string when provided")

        now = time.monotonic()
        exact_key = (bot, chat_id, text)
        with self._lock:
            if idem_id and idem_id in self._seen_ids:
                self.stats["deduped"] += 1
                return {**self._seen_ids[idem_id], "deduped": True}
            # Purge stale exact-dedup entries
            while self._recent_exact:
                first_k, first_t = next(iter(self._recent_exact.items()))
                if (now - first_t) > self.dedup_window_seconds:
                    self._recent_exact.popitem(last=False)
                else:
                    break
            if exact_key in self._recent_exact and not body.get("allow_duplicate"):
                self.stats["deduped"] += 1
                return {"ok": True, "bot": bot, "chat_id": chat_id, "deduped": True, "reason": "recent_exact_duplicate"}

        bot_token = load_bot_token(bot, self.bot_envs)
        try:
            receipts = self._sender(bot_token, chat_id, text)
            result = {"ok": True, "bot": bot, "chat_id": chat_id, "chunks": len(receipts), "deduped": False}
            with self._lock:
                self.stats["sent"] += 1
                self._recent_exact[exact_key] = time.monotonic()
                if idem_id:
                    self._seen_ids[idem_id] = result
                    while len(self._seen_ids) > 1000:
                        self._seen_ids.popitem(last=False)
            return result
        except Exception as exc:
            LOG.warning("Direct Telegram send failed (%s); spooling for retry.", exc)
            with self._lock:
                self.stats["failed"] += 1
                self.stats["spooled"] += 1
                self._append_spool({
                    "bot": bot, "chat_id": chat_id, "text": text,
                    "id": idem_id, "attempts": 1, "created_at": time.time(),
                })
            return {"ok": False, "queued": True, "bot": bot, "chat_id": chat_id, "error": str(exc)[:200]}

    def drain_spool_once(self) -> int:
        with self._lock:
            if not self.spool_path.is_file():
                return 0
            lines = [ln for ln in self.spool_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if not lines:
                return 0
            self.spool_path.write_text("", encoding="utf-8")

        remaining: list[dict] = []
        delivered = 0
        for ln in lines:
            try:
                item = json.loads(ln)
            except ValueError:
                continue
            try:
                bot_token = load_bot_token(item["bot"], self.bot_envs)
                self._sender(bot_token, int(item["chat_id"]), item["text"])
                delivered += 1
                with self._lock:
                    self.stats["sent"] += 1
            except Exception as exc:
                item["attempts"] = int(item.get("attempts", 1)) + 1
                item["last_error"] = str(exc)[:200]
                if item["attempts"] <= 20:
                    remaining.append(item)
                else:
                    LOG.error("Dropping spooled message after %d failed attempts.", item["attempts"])
        if remaining:
            with self._lock:
                with self.spool_path.open("a", encoding="utf-8") as fh:
                    for item in remaining:
                        fh.write(json.dumps(item, sort_keys=True) + "\n")
        return delivered

    def spool_loop(self) -> None:
        backoff = 10.0
        while not self._stop.is_set():
            self._spool_wake.wait(timeout=backoff)
            self._spool_wake.clear()
            if self._stop.is_set():
                break
            try:
                delivered = self.drain_spool_once()
                if delivered > 0:
                    backoff = 10.0
                elif self.spool_path.is_file() and self.spool_path.stat().st_size > 0:
                    backoff = min(300.0, backoff * 2.0)
                else:
                    backoff = 60.0
            except Exception as exc:
                LOG.warning("Spool drain error: %s", exc)
                backoff = min(300.0, backoff * 2.0)


def make_handler(core: MessengerCore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            LOG.debug(fmt, *args)

        def _json(self, code: int, body: dict) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._json(200, core.health())
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not core.authorized(self.headers.get("Authorization")):
                self._json(401, {"error": "unauthorized"})
                return
            if self.path != "/send":
                self._json(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 262144:
                    raise ValueError("invalid content length")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
                result = core.send(body)
                self._json(200 if result.get("ok") else 202, result)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                self._json(500, {"error": str(exc)})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone CointOS core outbound messaging daemon.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_FILE)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    cfg = load_config(args.config)
    chat_env = os.environ.get("COINTOS_MESSENGER_CHAT_ID")
    default_chat_id = int(chat_env) if chat_env else (int(cfg["default_chat_id"]) if cfg.get("default_chat_id") is not None else None)
    core = MessengerCore(
        state_dir=args.state_dir,
        bot_envs=resolve_bot_envs(cfg),
        default_chat_id=default_chat_id,
        fallback_token_files=resolve_fallback_token_files(cfg),
    )
    server = ThreadingHTTPServer((args.host, args.port), make_handler(core))

    def _stop(_sig: int, _frame: object) -> None:
        core._stop.set()
        core._spool_wake.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    spool_thread = threading.Thread(target=core.spool_loop, daemon=True)
    spool_thread.start()
    LOG.info("CointOS messenger listening on http://%s:%d", args.host, args.port)
    try:
        server.serve_forever()
    finally:
        core._stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
