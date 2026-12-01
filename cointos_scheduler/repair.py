"""Independent startup repair helper coordinated via install.lock."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time


DEFAULT_STATE_DIR = Path.home() / '.local/state/cointos-scheduler'
DEFAULT_LOCK_PATH = DEFAULT_STATE_DIR / 'install.lock'
DEFAULT_RECEIPT_PATH = DEFAULT_STATE_DIR / 'repair-receipt.json'
DEFAULT_UNITS = (
    'cointos-inference.service',
    'cointos-scheduler@cointel.service',
    'cointos@cointel.service',
)


class InstallLock:
    """Non-blocking flock guard preventing collision with scripts/install."""

    def __init__(self, lock_path: str | Path = DEFAULT_LOCK_PATH, owner: str = 'repair'):
        self.lock_path = Path(lock_path).expanduser()
        self.owner = owner
        self._fd: int | None = None
        self.acquired = False

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            self.acquired = False
            return False

        self._fd = fd
        self.acquired = True
        payload = json.dumps({'owner': self.owner, 'pid': os.getpid(), 'acquired_at': time.time()})
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, (payload + '\n').encode('utf-8'))
        return True

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
                self.acquired = False

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def _default_runner(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)


def _run_cmd(runner, argv: list[str]) -> tuple[int, str, str]:
    result = runner(argv)
    if isinstance(result, subprocess.CompletedProcess):
        return result.returncode, result.stdout or '', result.stderr or ''
    if isinstance(result, tuple) and len(result) == 3:
        return int(result[0]), str(result[1] or ''), str(result[2] or '')
    raise TypeError(f'Unsupported command runner result: {type(result).__name__}')


def inspect_unit(unit: str, runner=_default_runner) -> dict:
    """Inspect a user systemd unit's ActiveState, SubState, Result, and NRestarts."""
    rc, stdout, stderr = _run_cmd(
        runner,
        [
            'systemctl',
            '--user',
            'show',
            unit,
            '--property=LoadState,ActiveState,SubState,Result,NRestarts',
        ],
    )
    props: dict[str, str] = {}
    for line in stdout.splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            props[k.strip()] = v.strip()

    active_state = props.get('ActiveState', 'unknown')
    load_state = props.get('LoadState', 'unknown')
    failed = active_state == 'failed' or props.get('Result') not in (None, '', 'success')
    return {
        'unit': unit,
        'rc': rc,
        'load_state': load_state,
        'active_state': active_state,
        'sub_state': props.get('SubState', 'unknown'),
        'result': props.get('Result', 'unknown'),
        'n_restarts': props.get('NRestarts', '0'),
        'failed': failed,
        'stderr': stderr.strip(),
    }


def read_unit_logs(unit: str, lines: int = 50, runner=_default_runner) -> list[str]:
    """Fetch bounded recent journal lines for a failed user unit."""
    _rc, stdout, _stderr = _run_cmd(
        runner,
        ['journalctl', '--user', '-u', unit, '-n', str(max(1, int(lines))), '--no-pager'],
    )
    return [line for line in stdout.splitlines() if line.strip()]


def _write_receipt(receipt_path: Path, receipt: dict) -> None:
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = receipt_path.parent / f'.{receipt_path.name}.{os.getpid()}.tmp'
    tmp.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, receipt_path)


def run_repair(
    units=DEFAULT_UNITS,
    lock_path: str | Path = DEFAULT_LOCK_PATH,
    receipt_path: str | Path = DEFAULT_RECEIPT_PATH,
    max_restarts: int = 1,
    log_lines: int = 50,
    dry_run: bool = False,
    runner=_default_runner,
    clock=time.time,
) -> dict:
    """Coordinate on install.lock, inspect failed units, run bounded recovery, and write a receipt."""
    lock_file = Path(lock_path).expanduser()
    receipt_file = Path(receipt_path).expanduser()
    bounded_restarts = max(0, int(max_restarts))

    lock = InstallLock(lock_file, owner='repair')
    with lock as acquired:
        if not acquired:
            receipt = {
                'timestamp': float(clock()),
                'status': 'skipped_install_lock',
                'lock_path': str(lock_file),
                'max_restarts': bounded_restarts,
                'units': {},
            }
            _write_receipt(receipt_file, receipt)
            return receipt

        unit_reports: dict[str, dict] = {}
        any_recovered = False
        any_degraded = False

        for unit in units:
            initial = inspect_unit(unit, runner=runner)
            if initial['load_state'] == 'not-found':
                unit_reports[unit] = {
                    'initial_state': initial,
                    'final_state': initial,
                    'action': 'not_installed',
                    'restarts_attempted': 0,
                    'logs': [],
                }
                continue

            if not initial['failed']:
                unit_reports[unit] = {
                    'initial_state': initial,
                    'final_state': initial,
                    'action': 'healthy',
                    'restarts_attempted': 0,
                    'logs': [],
                }
                continue

            logs = read_unit_logs(unit, lines=log_lines, runner=runner)
            final = initial
            attempts = 0

            if not dry_run:
                for _ in range(bounded_restarts):
                    attempts += 1
                    _run_cmd(runner, ['systemctl', '--user', 'reset-failed', unit])
                    _run_cmd(runner, ['systemctl', '--user', 'restart', unit])
                    final = inspect_unit(unit, runner=runner)
                    if not final['failed'] and final['active_state'] == 'active':
                        break

            recovered = not final['failed'] and final['active_state'] == 'active'
            if recovered:
                any_recovered = True
                action = 'recovered'
            else:
                any_degraded = True
                action = 'dry_run_failed' if dry_run else 'unrecovered'

            unit_reports[unit] = {
                'initial_state': initial,
                'final_state': final,
                'action': action,
                'restarts_attempted': attempts,
                'logs': logs,
            }

        if any_degraded:
            status = 'degraded'
        elif any_recovered:
            status = 'recovered'
        else:
            status = 'ok'

        receipt = {
            'timestamp': float(clock()),
            'status': status,
            'lock_path': str(lock_file),
            'max_restarts': bounded_restarts,
            'dry_run': bool(dry_run),
            'units': unit_reports,
        }
        _write_receipt(receipt_file, receipt)
        return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='CointOS independent startup repair helper')
    parser.add_argument('--unit', action='append', dest='units', help='User systemd unit to check (repeatable)')
    parser.add_argument('--lock-path', default=str(DEFAULT_LOCK_PATH))
    parser.add_argument('--receipt-path', default=str(DEFAULT_RECEIPT_PATH))
    parser.add_argument('--max-restarts', type=int, default=1)
    parser.add_argument('--log-lines', type=int, default=50)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)

    receipt = run_repair(
        units=tuple(args.units) if args.units else DEFAULT_UNITS,
        lock_path=args.lock_path,
        receipt_path=args.receipt_path,
        max_restarts=args.max_restarts,
        log_lines=args.log_lines,
        dry_run=args.dry_run,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 1 if receipt['status'] == 'degraded' else 0


if __name__ == '__main__':
    sys.exit(main())
