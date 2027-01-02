"""Read-only, metadata-only live runtime verification probes for CointOS."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, asdict
import json
from pathlib import Path
import sqlite3
import sys
import time
import urllib.error
import urllib.request


@dataclass
class ProbeResult:
    name: str
    ok: bool
    detail: str


def _http_json(url: str, *, token: str | None = None, timeout: float = 5.0):
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode('utf-8'))


def load_profile_endpoints(profile: str = 'cointel', config_path: Path | None = None) -> dict:
    """Resolve controller, scheduler, and read-only SQLite paths for a CointOS profile."""
    cfg_file = config_path or (Path.home() / '.config' / 'cointos' / f'{profile}.json')
    cfg = json.loads(cfg_file.read_text(encoding='utf-8')) if cfg_file.is_file() else {}
    host = cfg.get('host', '127.0.0.1')
    port = cfg.get('port', 4222)
    controller_url = f'http://{host}:{port}'
    state_root = Path(cfg['root']).expanduser() if cfg.get('root') else (Path.home() / '.local' / 'state' / 'cointos' / profile)
    controller_token_file = Path(cfg['token_file']).expanduser() if cfg.get('token_file') else (state_root / 'token')
    controller_token = controller_token_file.read_text(encoding='utf-8').strip() if controller_token_file.is_file() else (cfg.get('token') or None)

    scheduler_url = str(cfg.get('scheduler_url') or 'http://127.0.0.1:4212').rstrip('/')
    scheduler_token_file = (
        Path(cfg['scheduler_token_file']).expanduser()
        if cfg.get('scheduler_token_file')
        else (Path.home() / '.local' / 'state' / 'cointos-scheduler' / profile / 'token')
    )
    scheduler_token = scheduler_token_file.read_text(encoding='utf-8').strip() if scheduler_token_file.is_file() else None
    db_path = state_root / 'events.sqlite3'
    scheduler_db_path = scheduler_token_file.parent / 'state.sqlite3'
    return {
        'profile': profile,
        'controller_url': controller_url.rstrip('/'),
        'controller_token': controller_token,
        'scheduler_url': scheduler_url,
        'scheduler_token': scheduler_token,
        'db_path': db_path,
        'scheduler_db_path': scheduler_db_path,
        'default_local_backend': cfg.get('default_local_backend') or 'local',
    }


def _http_sse_first_json(url: str, *, token: str | None = None, timeout: float = 5.0, required_keys: tuple[str, ...] = ()) -> dict:
    """Read the first JSON `data:` frame containing `required_keys` from an SSE endpoint and close immediately."""
    headers = {'Accept': 'text/event-stream'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(url, headers=headers)
    deadline = time.monotonic() + timeout
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f'HTTP {resp.status}')
        event_name = 'message'
        for _ in range(200):
            if time.monotonic() > deadline:
                break
            raw = resp.readline()
            if not raw:
                break
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            if not line:
                event_name = 'message'
                continue
            if line.startswith('event:'):
                event_name = line[6:].strip()
            elif line.startswith('data: ') and event_name == 'message':
                frame = json.loads(line[6:])
                if isinstance(frame, dict) and all(k in frame for k in required_keys):
                    return frame
    raise RuntimeError(f'no SSE frame with keys {required_keys} received before timeout')


def _http_sse_first_throughput(url: str, *, token: str | None = None, timeout: float = 5.0) -> dict:
    return _http_sse_first_json(url, token=token, timeout=timeout, required_keys=('tau_seconds',))


def _is_model_facing(sub: dict) -> bool:
    return (
        bool(sub.get('target'))
        and not sub.get('sink')
        and not sub.get('condition')
        and sub.get('action') not in ('spawn', 'respawn', 'emit')
    )


def probe_db_invariants(db_path: Path, *, max_pending_age_seconds: float = 120.0) -> list[ProbeResult]:
    """Check metadata-only SQLite invariants without reading private message bodies."""
    results: list[ProbeResult] = []
    if not db_path.is_file():
        return [ProbeResult('db.present', False, f'missing events database: {db_path}')]

    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        identities = {
            row[0]: json.loads(row[1])
            for row in conn.execute("SELECT id, body FROM objects WHERE kind='identities'")
        }
        subs = [json.loads(row[0]) for row in conn.execute("SELECT body FROM objects WHERE kind='subscriptions'")]
        sources = [json.loads(row[0]) for row in conn.execute("SELECT body FROM objects WHERE kind='sources'")]

        # 1. No duplicate enabled model-facing subscriptions per (target, stream) for persistent identities.
        by_key: dict[tuple[str, str], list[str]] = {}
        for sub in subs:
            if not sub.get('enabled', True) or sub.get('execution') or not _is_model_facing(sub):
                continue
            by_key.setdefault((str(sub['target']), str(sub.get('stream', ''))), []).append(str(sub.get('id', '')))
        dups = {k: sorted(v) for k, v in by_key.items() if len(v) > 1}
        results.append(ProbeResult(
            'db.single_model_subscription_per_stream',
            not dups,
            '0 duplicate persistent model-facing subscriptions' if not dups else f'duplicates: {dups}',
        ))

        # 2. No active operational traces (enabled subscriptions or enabled owned sources) for deleted identities.
        deleted_ids = {iid for iid, rec in identities.items() if rec.get('state') == 'deleted'}
        orphan_subs = [
            sub['id'] for sub in subs
            if sub.get('enabled', True) and sub.get('target') in deleted_ids
        ]
        orphan_sources = [
            src['id'] for src in sources
            if src.get('enabled', True) and (
                src.get('owner') in deleted_ids
                or any(str(src.get('id', '')).startswith(f'schedule.{iid}.') for iid in deleted_ids)
            )
        ]
        results.append(ProbeResult(
            'db.no_deleted_identity_active_traces',
            not orphan_subs and not orphan_sources,
            '0 orphaned traces for deleted identities'
            if not orphan_subs and not orphan_sources
            else f'orphan_subs={orphan_subs}, orphan_sources={orphan_sources}',
        ))

        # 3. No stuck pending/admitting/uncertain deliveries for active (non-held) persistent identities.
        # Pending deliveries intentionally retained by an explicit hold (stopped/paused
        # job, inactive identity, paused scheduled job) come from the health sidecar's
        # single hold-reason list rather than counting as stuck.
        from .health_sidecar import INTENTIONALLY_HELD_DELIVERY_ERRORS
        held_errors = set(INTENTIONALLY_HELD_DELIVERY_ERRORS)
        active_ids = {iid for iid, rec in identities.items() if rec.get('state') == 'active'}
        now = time.time()
        stuck: list[tuple[str, str, str | None]] = []
        for did, eid, target, status, error in conn.execute(
            "SELECT id, event, target, status, error FROM deliveries "
            "WHERE status IN ('pending', 'admitting', 'uncertain')"
        ):
            if target not in active_ids:
                continue
            if status == 'pending' and error in held_errors:
                continue
            ev_row = conn.execute("SELECT at FROM events WHERE id=?", (eid,)).fetchone()
            age = (now - float(ev_row[0])) if ev_row and ev_row[0] is not None else max_pending_age_seconds + 1.0
            if age >= max_pending_age_seconds:
                stuck.append((did[:12], target, error))
        results.append(ProbeResult(
            'db.no_stuck_active_deliveries',
            not stuck,
            f'0 stuck active deliveries (>{int(max_pending_age_seconds)}s)' if not stuck else f'stuck={stuck}',
        ))

        # 4. Outbound user-facing delivery receipts (mailbox.* and user.messages) survive context rebuild.
        from . import context as event_context
        conn.row_factory = sqlite3.Row
        missing_receipts = []
        active_idents = [iid for iid, info in identities.items() if info.get('state') == 'active']
        for iid in active_idents:
            recent = [
                r[0] for r in conn.execute(
                    "SELECT id FROM events WHERE (stream LIKE 'mailbox.%' OR stream='user.messages') "
                    "AND publisher=? AND type='message.sent' ORDER BY seq DESC LIMIT 3",
                    (iid,),
                )
            ]
            if recent:
                delivered = event_context.delivered_event_ids(conn, iid)
                for eid in recent:
                    if eid not in delivered:
                        missing_receipts.append((iid, eid))
        results.append(ProbeResult(
            'messaging.outbound_receipts_replayed',
            not missing_receipts,
            'all recent mailbox.* and user.messages outbound receipts included in rebuilt history'
            if not missing_receipts else f'missing={missing_receipts}',
        ))

        # 5. Active private identities' recent outbound mailbox.dashboard-chat replies are not
        # prematurely tombstoned while inbound messages from the same window remain retained.
        tombstoned_outbound = []
        for iid in active_idents:
            defn = identities[iid].get('definition')
            priv = defn.get('privacy') if isinstance(defn, dict) else None
            if not (isinstance(priv, dict) and priv.get('diagnostics') is False):
                continue
            inbound_floor = conn.execute(
                "SELECT MIN(seq) FROM events WHERE stream='agent.messages' AND type='message.sent' "
                "AND publisher='mailbox:dashboard-chat' AND json_extract(payload,'$.to')=? "
                "AND COALESCE(json_extract(payload,'$.content_retained'), 1) != 0",
                (iid,),
            ).fetchone()
            floor_seq = inbound_floor[0] if inbound_floor and inbound_floor[0] is not None else None
            if floor_seq is None:
                continue
            latest_out = conn.execute(
                "SELECT id, seq, json_extract(payload,'$.content_retained') FROM events "
                "WHERE stream='mailbox.dashboard-chat' AND publisher=? AND type='message.sent' "
                "ORDER BY seq DESC LIMIT 1",
                (iid,),
            ).fetchone()
            if latest_out and latest_out[1] >= floor_seq and latest_out[2] == 0:
                tombstoned_outbound.append((iid, latest_out[0]))
        results.append(ProbeResult(
            'retention.private_outbound_chat_retained',
            not tombstoned_outbound,
            'active private identities retain in-window outbound dashboard-chat replies'
            if not tombstoned_outbound else f'tombstoned={tombstoned_outbound}',
        ))

        # 6. No active identity stuck in a repeated unhandled-user-message escalation loop.
        looping_unhandled = [
            f'{iid}:{eid}(x{esc})'
            for iid, eid, esc in conn.execute(
                "SELECT json_extract(r.body,'$.identity'), json_extract(r.body,'$.event_id'), "
                "COALESCE(json_extract(r.body,'$.escalation_count'), 0) "
                "FROM objects r JOIN objects i ON i.kind='identities' "
                "AND i.id=json_extract(r.body,'$.identity') "
                "WHERE r.kind='telegram_reply_state' "
                "AND json_extract(r.body,'$.handled_at') IS NULL "
                "AND json_extract(r.body,'$.message_id') IS NOT NULL "
                "AND json_extract(i.body,'$.state')='active' "
                "AND COALESCE(json_extract(r.body,'$.escalation_count'), 0) >= 3"
            )
        ]
        results.append(ProbeResult(
            'messaging.no_stale_unhandled_user_messages',
            not looping_unhandled,
            '0 active identities stuck in unhandled-reply escalation loops'
            if not looping_unhandled else f'looping={looping_unhandled}',
        ))
    finally:
        conn.close()
    return results


def probe_scheduler_db_invariants(db_path: Path) -> list[ProbeResult]:
    """Check metadata-only scheduler SQLite invariants using indexed queries."""
    results: list[ProbeResult] = []
    if not db_path.is_file():
        return [ProbeResult('scheduler_db.present', False, f'missing scheduler database: {db_path}')]

    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        # 1. No active instance blocked in worker crash-loop recovery.
        blocked = [
            f'{ident}:{state}'
            for ident, state, is_blocked in conn.execute(
                "SELECT id, json_extract(body,'$.state'), json_extract(body,'$.worker_recovery.blocked') "
                "FROM records WHERE kind='instances' AND ("
                "  COALESCE(json_extract(body,'$.state'),'') NOT IN ('stopped','deleted','complete','exhausted','failed')"
                "  OR json_extract(body,'$.retire_pending') IS NOT NULL"
                "  OR (json_extract(body,'$.driver') = 'external' AND json_extract(body,'$.client_pid') IS NOT NULL AND COALESCE(json_extract(body,'$.state'),'') != 'deleted')"
                "  OR (COALESCE(json_extract(body,'$.state'),'') = 'failed' AND json_extract(body,'$.pid') IS NOT NULL)"
                ")"
            )
            if is_blocked
        ]
        results.append(ProbeResult(
            'scheduler_db.no_crash_looping_instances',
            not blocked,
            '0 crash-loop blocked instances' if not blocked else f'blocked={blocked}',
        ))

        # 2. No running inference records orphaned on missing or terminal instances.
        orphaned = []
        for rid, inst_id in conn.execute(
            "SELECT id, json_extract(body,'$.instance') FROM records "
            "WHERE kind='inference' AND json_extract(body,'$.state')='running'"
        ):
            if not inst_id:
                orphaned.append((str(rid)[:12], None, None))
                continue
            row = conn.execute(
                "SELECT json_extract(body,'$.state') FROM records WHERE kind='instances' AND id=?",
                (inst_id,),
            ).fetchone()
            if row is None or row[0] in ('stopped', 'deleted', 'complete', 'exhausted'):
                orphaned.append((str(rid)[:12], inst_id, row[0] if row else None))
        results.append(ProbeResult(
            'scheduler_db.no_orphaned_running_inference',
            not orphaned,
            '0 orphaned running inference records' if not orphaned else f'orphaned={orphaned}',
        ))
    finally:
        conn.close()
    return results


def run_probes(
    endpoints: dict,
    *,
    timeout: float = 5.0,
    max_sidecar_age_seconds: float = 300.0,
    max_pending_age_seconds: float = 120.0,
) -> list[ProbeResult]:
    """Run all live HTTP and read-only DB probes and return structured results."""
    results: list[ProbeResult] = []
    ctrl_url = endpoints['controller_url']
    ctrl_tok = endpoints.get('controller_token')
    sched_url = endpoints['scheduler_url']
    sched_tok = endpoints.get('scheduler_token')

    # 1. Controller /health
    try:
        status, body = _http_json(f'{ctrl_url}/health', timeout=timeout)
        ok = status == 200 and bool(body.get('ok'))
        results.append(ProbeResult('controller.health', ok, f'HTTP {status} ok={body.get("ok")}'))
    except Exception as exc:
        results.append(ProbeResult('controller.health', False, str(exc)))

    # 2. Controller /dashboard/data (sources + health sidecar freshness)
    try:
        status, snap = _http_json(f'{ctrl_url}/dashboard/data', token=ctrl_tok, timeout=timeout)
        counts = snap.get('counts') or {}
        src = counts.get('sources') or {}
        unhealthy = int(src.get('unhealthy', 0))
        results.append(ProbeResult(
            'controller.sources_healthy',
            status == 200 and unhealthy == 0,
            f'healthy={src.get("healthy")}/{src.get("total")} unhealthy={unhealthy}',
        ))
        health = snap.get('health') or {}
        last_probe = health.get('last_probe_at')
        now = float(snap.get('now') or time.time())
        if isinstance(last_probe, (int, float)):
            age = max(0.0, now - float(last_probe))
            results.append(ProbeResult(
                'sidecar.probe_fresh',
                age <= max_sidecar_age_seconds,
                f'last_probe_age={age:.1f}s (limit {int(max_sidecar_age_seconds)}s)',
            ))
        else:
            results.append(ProbeResult('sidecar.probe_fresh', False, 'no last_probe_at reported'))
        alerts = health.get('alerts') or []
        alert_summary = ', '.join(
            f"{a.get('type', 'unknown')}(x{a.get('count', 1)})" if isinstance(a, dict) else str(a)
            for a in alerts[:5]
        )
        results.append(ProbeResult(
            'sidecar.no_active_alerts',
            len(alerts) == 0,
            '0 active health alerts' if not alerts else f'{len(alerts)} active alert(s): {alert_summary}',
        ))
        unhealthy_identities = []
        for ident in snap.get('identities') or []:
            if not isinstance(ident, dict):
                continue
            desired = ident.get('desired_state') or ident.get('state')
            phase = ident.get('actual_phase')
            if desired in ('stopped', 'paused', 'deleted') or phase in ('stopped', 'paused', 'deleted'):
                continue
            if phase in ('failed', 'exhausted', 'error', 'unknown', 'crash_loop'):
                unhealthy_identities.append(f'{ident.get("id")}:{phase}')
        results.append(ProbeResult(
            'controller.identities_healthy',
            not unhealthy_identities,
            'all active identities healthy' if not unhealthy_identities else f'unhealthy={unhealthy_identities}',
        ))
    except Exception as exc:
        results.append(ProbeResult('controller.dashboard_data', False, str(exc)))

    # 2b. Dashboard /dashboard/metrics and live SSE /dashboard/stream
    try:
        m_status, m_body = _http_json(f'{ctrl_url}/dashboard/metrics', token=ctrl_tok, timeout=timeout)
        m_ok = (
            m_status == 200
            and isinstance(m_body, dict)
            and isinstance(m_body.get('decode_tps'), (int, float))
            and isinstance(m_body.get('prefill_tps'), (int, float))
            and isinstance(m_body.get('host'), dict)
        )
        results.append(ProbeResult(
            'dashboard.metrics',
            m_ok,
            f'HTTP {m_status} decode_tps={m_body.get("decode_tps")} prefill_tps={m_body.get("prefill_tps")}',
        ))
    except Exception as exc:
        results.append(ProbeResult('dashboard.metrics', False, str(exc)))

    try:
        frame = _http_sse_first_throughput(f'{ctrl_url}/dashboard/stream', token=ctrl_tok, timeout=timeout)
        s_ok = (
            isinstance(frame.get('tau_seconds'), (int, float))
            and frame['tau_seconds'] > 0
            and isinstance(frame.get('now'), (int, float))
            and isinstance(frame.get('decoding'), bool)
            and isinstance(frame.get('prefilling'), bool)
            and isinstance(frame.get('decode_tps'), (int, float))
            and isinstance(frame.get('prefill_tps'), (int, float))
        )
        results.append(ProbeResult(
            'dashboard.stream_live',
            s_ok,
            f'tau={frame.get("tau_seconds")}s decoding={frame.get("decoding")} prefilling={frame.get("prefilling")} '
            f'decode_tps={frame.get("decode_tps")} prefill_tps={frame.get("prefill_tps")}',
        ))
    except Exception as exc:
        results.append(ProbeResult('dashboard.stream_live', False, str(exc)))

    # 2c. Desktop/Android Hub loopback interaction_station & live rates SSE endpoints
    try:
        st_status, st_body = _http_json(f'{ctrl_url}/dashboard/chat/station', token=ctrl_tok, timeout=timeout)
        station_val = st_body.get('station') if isinstance(st_body, dict) else None
        st_ok = st_status == 200 and isinstance(st_body, dict) and (station_val is None or (isinstance(station_val, str) and bool(station_val)))
        results.append(ProbeResult(
            'hub.interaction_station',
            st_ok,
            f'HTTP {st_status} station={station_val!r}',
        ))
    except Exception as exc:
        results.append(ProbeResult('hub.interaction_station', False, str(exc)))

    try:
        r_frame = _http_sse_first_json(
            f'{ctrl_url}/dashboard/chat/rates', token=ctrl_tok, timeout=timeout,
            required_keys=('at', 'decode_tps', 'prefill_tps'),
        )
        r_ok = (
            isinstance(r_frame.get('at'), (int, float))
            and isinstance(r_frame.get('decode_tps'), (int, float))
            and isinstance(r_frame.get('prefill_tps'), (int, float))
        )
        results.append(ProbeResult(
            'hub.loopback_rates_stream',
            r_ok,
            f'decode_tps={r_frame.get("decode_tps")} prefill_tps={r_frame.get("prefill_tps")}',
        ))
    except Exception as exc:
        results.append(ProbeResult('hub.loopback_rates_stream', False, str(exc)))

    # 3. Scheduler /health, /capabilities, and /telemetry
    try:
        status, body = _http_json(f'{sched_url}/health', token=sched_tok, timeout=timeout)
        ok = status == 200 and bool(body.get('ok', True))
        results.append(ProbeResult('scheduler.health', ok, f'HTTP {status}'))
    except Exception as exc:
        results.append(ProbeResult('scheduler.health', False, str(exc)))

    try:
        status, caps = _http_json(f'{sched_url}/capabilities', token=sched_tok, timeout=timeout)
        proto = int(caps.get('execution_protocol', 0))
        modes = set(caps.get('input_modes') or ())
        ok = status == 200 and proto >= 2 and {'inject', 'queue'} <= modes
        results.append(ProbeResult('scheduler.capabilities', ok, f'protocol={proto} modes={sorted(modes)}'))
    except Exception as exc:
        results.append(ProbeResult('scheduler.capabilities', False, str(exc)))

    try:
        status, alarm = _http_json(f'{sched_url}/local-agents/prefill-alarm', token=sched_tok, timeout=timeout)
        latched = bool(alarm.get('latched')) if isinstance(alarm, dict) else True
        ok = status == 200 and isinstance(alarm, dict) and not latched
        results.append(ProbeResult(
            'scheduler.prefill_alarm',
            ok,
            f'HTTP {status} latched={latched} ratio={alarm.get("prefill_ratio")} work_s={alarm.get("work_s")}'
            if isinstance(alarm, dict) else f'HTTP {status}',
        ))
    except Exception as exc:
        results.append(ProbeResult('scheduler.prefill_alarm', False, str(exc)))

    try:
        status, telem = _http_json(f'{sched_url}/telemetry', token=sched_tok, timeout=timeout)
        ok = status == 200 and isinstance(telem, dict)
        results.append(ProbeResult('scheduler.telemetry', ok, f'HTTP {status} keys={len(telem) if isinstance(telem, dict) else 0}'))
        if ok:
            la = (telem.get('admission') or {}).get('local_agents') if isinstance(telem.get('admission'), dict) else None
            if isinstance(la, dict) and la:
                gcap = la.get('general_cap')
                ecap = la.get('exempt_cap')
                active = la.get('active', 0)
                benched = la.get('benched', 0)
                overloaded = bool(la.get('overloaded'))
                la_ok = isinstance(gcap, int) and gcap >= 1 and isinstance(ecap, int) and ecap >= 1 and isinstance(active, int) and active >= 0
                results.append(ProbeResult(
                    'scheduler.local_agents',
                    la_ok,
                    f'active={active} benched={benched} caps={gcap}/{ecap} overloaded={overloaded}',
                ))
            mem = telem.get('memory')
            if isinstance(mem, dict) and 'available' in mem:
                headroom = mem.get('headroom_bytes')
                mem_ok = bool(mem.get('available')) and isinstance(headroom, (int, float)) and headroom >= 0
                gib = f'{headroom / (1024 ** 3):.1f} GiB' if isinstance(headroom, (int, float)) else 'unknown'
                results.append(ProbeResult('scheduler.memory_headroom', mem_ok, f'headroom={gib}'))
            insts = telem.get('instances')
            if isinstance(insts, dict):
                active_holders = [
                    owner for owner, info in insts.items()
                    if isinstance(info, dict) and ((info.get('reading') or 0) > 0 or (info.get('decoding') or 0) > 0)
                ]
                results.append(ProbeResult(
                    'scheduler.single_gpu_phase_authority',
                    len(active_holders) <= 1,
                    f'active_slice_holders={len(active_holders)}'
                    + ('' if len(active_holders) <= 1 else f' ({active_holders})'),
                ))
    except Exception as exc:
        results.append(ProbeResult('scheduler.telemetry', False, str(exc)))

    # 4. Scheduler /backends + local inference /v1/models
    try:
        status, backends = _http_json(f'{sched_url}/backends', token=sched_tok, timeout=timeout)
        ok = status == 200 and isinstance(backends, dict) and len(backends) > 0
        results.append(ProbeResult('scheduler.backends', ok, f'count={len(backends) if isinstance(backends, dict) else 0}'))
        local_urls: dict[str, str] = {}
        if isinstance(backends, dict):
            default_local = endpoints.get('default_local_backend') or 'local'
            for name, info in backends.items():
                if not isinstance(info, dict):
                    continue
                is_local = info.get('location') == 'local' or info.get('locality') == 'local' or name == default_local
                url = info.get('url') or info.get('base_url')
                if is_local and isinstance(url, str) and url and info.get('available', True):
                    norm = url.rstrip('/')
                    if norm not in local_urls or name == default_local:
                        local_urls[norm] = name
        for url, name in sorted(local_urls.items()):
            try:
                m_status, m_body = _http_json(f'{url}/v1/models', timeout=timeout)
                models = m_body.get('data') if isinstance(m_body, dict) else None
                ok_m = m_status == 200 and isinstance(models, list) and len(models) > 0
                results.append(ProbeResult(
                    f'inference.{name}',
                    ok_m,
                    f'HTTP {m_status} models={len(models) if isinstance(models, list) else 0} ({url})',
                ))
            except Exception as exc:
                results.append(ProbeResult(f'inference.{name}', False, f'{url}: {exc}'))
    except Exception as exc:
        results.append(ProbeResult('scheduler.backends', False, str(exc)))

    # 5. Read-only SQLite invariants
    db_path = endpoints.get('db_path')
    if db_path is not None:
        results.extend(probe_db_invariants(Path(db_path), max_pending_age_seconds=max_pending_age_seconds))
    scheduler_db_path = endpoints.get('scheduler_db_path')
    if scheduler_db_path is not None:
        results.extend(probe_scheduler_db_invariants(Path(scheduler_db_path)))

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run read-only live runtime verification probes for CointOS.')
    parser.add_argument('--profile', default='cointel', help='CointOS profile name (default: cointel).')
    parser.add_argument('--config', type=Path, default=None, help='Explicit path to CointOS profile JSON.')
    parser.add_argument('--timeout', type=float, default=5.0, help='Per-request HTTP timeout in seconds.')
    parser.add_argument('--soak', type=float, default=0.0, help='Optional soak duration in seconds.')
    parser.add_argument('--interval', type=float, default=15.0, help='Soak polling interval in seconds.')
    parser.add_argument('--json', action='store_true', dest='as_json', help='Emit structured JSON output.')
    args = parser.parse_args(argv)

    endpoints = load_profile_endpoints(args.profile, args.config)
    deadline = time.monotonic() + max(0.0, args.soak)
    passes = 0
    all_ok = True
    last_results: list[ProbeResult] = []
    while True:
        passes += 1
        last_results = run_probes(endpoints, timeout=args.timeout)
        if not all(item.ok for item in last_results):
            all_ok = False
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(args.interval, remaining))

    if args.as_json:
        print(json.dumps({
            'ok': all_ok,
            'passes': passes,
            'profile': endpoints['profile'],
            'results': [asdict(item) for item in last_results],
        }, indent=2))
    else:
        for item in last_results:
            marker = 'PASS' if item.ok else 'FAIL'
            print(f'[{marker}] {item.name}: {item.detail}')
        print(f'Summary: {"OK" if all_ok else "FAILED"} ({sum(i.ok for i in last_results)}/{len(last_results)} passed, {passes} pass(es))')
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
