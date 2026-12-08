"""User-session helper that restarts operator-allowlisted systemd user units on request."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time


DEFAULT_CONFIG = Path.home() / '.config/cointos/service-restart-helper.json'
DEFAULT_AUDIT_LOG = Path.home() / '.local/state/cointos/service-restart-audit.jsonl'
DEFAULT_POLL_SECONDS = 1.0
UNIT_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9@._:-]*\.service$')


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(content)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _append_audit(audit_log, entry):
    audit_log = Path(audit_log)
    audit_log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n'
    fd = os.open(str(audit_log), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as handle:
        handle.write(line)


def load_config(path):
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(raw, dict):
        raise ValueError('helper config must be a JSON object')
    watch_dirs = raw.get('watch_dirs', [])
    if isinstance(watch_dirs, str):
        watch_dirs = [watch_dirs]
    if not isinstance(watch_dirs, list) or not all(isinstance(d, str) and d for d in watch_dirs):
        raise ValueError('watch_dirs must be a list of directory paths')
    allowlist_raw = raw.get('allowlist', {})
    allowlist = {}
    if isinstance(allowlist_raw, list):
        for unit in allowlist_raw:
            if not isinstance(unit, str) or not UNIT_RE.match(unit):
                raise ValueError(f'invalid allowlist unit: {unit!r}')
            allowlist[unit] = None
    elif isinstance(allowlist_raw, dict):
        for unit, requesters in allowlist_raw.items():
            if not isinstance(unit, str) or not UNIT_RE.match(unit):
                raise ValueError(f'invalid allowlist unit: {unit!r}')
            if requesters is None:
                allowlist[unit] = None
            elif isinstance(requesters, list) and all(isinstance(r, str) and r for r in requesters):
                allowlist[unit] = set(requesters)
            else:
                raise ValueError(f'invalid requesters for unit {unit!r}')
    else:
        raise ValueError('allowlist must be a list of unit names or mapping of unit to allowed requesters')
    poll = raw.get('poll_seconds', DEFAULT_POLL_SECONDS)
    if not isinstance(poll, (int, float)) or isinstance(poll, bool) or poll <= 0:
        raise ValueError('poll_seconds must be a positive number')
    audit_log = Path(raw.get('audit_log') or DEFAULT_AUDIT_LOG).expanduser()
    return {
        'watch_dirs': [Path(d).expanduser() for d in watch_dirs],
        'allowlist': allowlist,
        'audit_log': audit_log,
        'poll_seconds': float(poll),
    }


def _authorized(allowlist, unit, requester):
    if not isinstance(unit, str) or not UNIT_RE.match(unit):
        return False, 'invalid unit name'
    if not isinstance(requester, str) or not requester.strip():
        return False, 'missing requester identity'
    if unit not in allowlist:
        return False, f'unit {unit!r} is not in allowlist'
    allowed_requesters = allowlist[unit]
    if allowed_requesters is not None and '*' not in allowed_requesters and requester not in allowed_requesters:
        return False, f'requester {requester!r} is not authorized for unit {unit!r}'
    return True, None


def default_runner(unit, timeout=30.0):
    restart = subprocess.run(
        ['systemctl', '--user', 'restart', '--', unit],
        capture_output=True, text=True, timeout=timeout,
    )
    if restart.returncode != 0:
        return {
            'ok': False,
            'returncode': restart.returncode,
            'error': (restart.stderr or restart.stdout or 'systemctl restart failed').strip(),
        }
    show = subprocess.run(
        [
            'systemctl', '--user', 'show', '--', unit,
            '-p', 'MainPID,ActiveState,SubState,ExecMainStartTimestamp,Result,NRestarts',
        ],
        capture_output=True, text=True, timeout=timeout,
    )
    props = {}
    for line in show.stdout.splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            props[key] = value
    pid = int(props['MainPID']) if props.get('MainPID', '').isdigit() else None
    return {
        'ok': True,
        'returncode': 0,
        'pid': pid,
        'active_state': props.get('ActiveState'),
        'sub_state': props.get('SubState'),
        'started_at': props.get('ExecMainStartTimestamp'),
        'result': props.get('Result'),
    }


def process_request_file(request_path, results_dir, config, runner=default_runner):
    request_path = Path(request_path)
    results_dir = Path(results_dir)
    ts = _now_iso()
    stem = request_path.stem
    result_path = results_dir / f'{stem}.json'

    if request_path.is_symlink():
        request_path.unlink(missing_ok=True)
        entry = {
            'timestamp': ts, 'request_id': stem, 'requester': None,
            'unit': None, 'reason': None, 'decision': 'rejected',
            'error': 'symlink request files are refused',
        }
        _append_audit(config['audit_log'], entry)
        _atomic_write(result_path, json.dumps({**entry, 'status': 'rejected'}, indent=2) + '\n')
        return entry

    try:
        raw_text = request_path.read_text(encoding='utf-8')
    finally:
        request_path.unlink(missing_ok=True)

    try:
        payload = json.loads(raw_text)
        if not isinstance(payload, dict):
            raise ValueError('request payload must be a JSON object')
    except (ValueError, json.JSONDecodeError) as exc:
        entry = {
            'timestamp': ts, 'request_id': stem, 'requester': None,
            'unit': None, 'reason': None, 'decision': 'rejected',
            'error': f'malformed request: {exc}',
        }
        _append_audit(config['audit_log'], entry)
        _atomic_write(result_path, json.dumps({**entry, 'status': 'rejected'}, indent=2) + '\n')
        return entry

    request_id = payload.get('id') if isinstance(payload.get('id'), str) and payload.get('id') else stem
    unit = payload.get('unit')
    requester = payload.get('requester')
    reason = payload.get('reason') if isinstance(payload.get('reason'), str) else None

    ok, err = _authorized(config['allowlist'], unit, requester)
    if not ok:
        entry = {
            'timestamp': ts, 'request_id': request_id, 'requester': requester,
            'unit': unit, 'reason': reason, 'decision': 'rejected', 'error': err,
        }
        _append_audit(config['audit_log'], entry)
        _atomic_write(result_path, json.dumps({**entry, 'status': 'rejected'}, indent=2) + '\n')
        return entry

    try:
        outcome = runner(unit)
    except Exception as exc:
        outcome = {'ok': False, 'returncode': -1, 'error': str(exc)}

    if outcome.get('ok'):
        entry = {
            'timestamp': ts, 'request_id': request_id, 'requester': requester,
            'unit': unit, 'reason': reason, 'decision': 'restarted',
            'returncode': outcome.get('returncode', 0),
            'pid': outcome.get('pid'),
            'active_state': outcome.get('active_state'),
            'sub_state': outcome.get('sub_state'),
            'started_at': outcome.get('started_at'),
            'result': outcome.get('result'),
        }
        status = 'ok'
    else:
        entry = {
            'timestamp': ts, 'request_id': request_id, 'requester': requester,
            'unit': unit, 'reason': reason, 'decision': 'failed',
            'returncode': outcome.get('returncode'),
            'error': outcome.get('error'),
        }
        status = 'failed'

    _append_audit(config['audit_log'], entry)
    _atomic_write(result_path, json.dumps({**entry, 'status': status}, indent=2) + '\n')
    return entry


def poll_once(config, runner=default_runner):
    processed = []
    for watch_dir in config['watch_dirs']:
        req_dir = watch_dir / 'requests'
        res_dir = watch_dir / 'results'
        req_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        res_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        entries = sorted(
            p for p in req_dir.iterdir()
            if p.name.endswith('.json') and not p.name.startswith('.')
        )
        for req_path in entries:
            processed.append(process_request_file(req_path, res_dir, config, runner=runner))
    return processed


def main(argv=None):
    parser = argparse.ArgumentParser(description='CointOS user-session service restart helper')
    parser.add_argument('--config', default=str(DEFAULT_CONFIG), help='Path to helper JSON config')
    parser.add_argument('--once', action='store_true', help='Process pending requests once and exit')
    args = parser.parse_args(argv)
    config_path = Path(args.config).expanduser()
    while True:
        config = load_config(config_path)
        poll_once(config)
        if args.once:
            break
        time.sleep(config['poll_seconds'])


if __name__ == '__main__':
    main()
