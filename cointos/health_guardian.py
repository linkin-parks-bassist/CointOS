"""Root-owned availability guard; uses stdlib and never runs inference or model code.

Install a snapshot outside the checkout. All user service commands drop privileges.
"""
import argparse
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import re
import pwd
import subprocess
import time

LOG = logging.getLogger('cointos-health-guardian')


# The system guardian only trusts approvals issued by the system manager.
GUARDIAN_UNIT = Path('/etc/systemd/system/cointos-health-guardian.service')
MAINTENANCE_TARGETS = {'inference', 'scheduler', 'cointos'}


def service_units(profile):
    return {'inference': 'cointos-inference.service',
            'scheduler': f'cointos-scheduler@{profile}.service',
            'cointos': f'cointos@{profile}.service'}


def window_unit(uid, profile):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', profile):
        raise ValueError('invalid profile')
    return f'cointos-maintenance-{uid}-{profile}.service'


def read_window(uid, profile, system):
    manager = '--system' if system else '--user'
    unit = window_unit(uid, profile)
    try:
        listed = subprocess.run(
            ['/usr/bin/systemctl', manager, 'list-units', '--plain',
             '--no-legend', '--state=active', 'cointos-maintenance-*'],
            capture_output=True, text=True, timeout=3)
        if listed.returncode or not any(
                line.split(None, 1)[0] == unit
                for line in listed.stdout.splitlines() if line.strip()):
            return None
        result = subprocess.run(
            ['/usr/bin/systemctl', manager, 'show', unit,
             '-p', 'ActiveState', '-p', 'Description', '-p', 'Transient'],
            capture_output=True, text=True, timeout=3)
        props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        if result.returncode or props.get('ActiveState') != 'active' or props.get('Transient') != 'yes':
            return None
        data = json.loads(props['Description'])
        if (not isinstance(data, dict) or not isinstance(data.get('targets'), list)
                or not data['targets'] or not set(data['targets']) <= MAINTENANCE_TARGETS
                or not isinstance(data.get('reason'), str) or not data['reason'].strip()
                or not 0 < data['expires_at'] - time.time() <= 86400):
            return None
        return data
    except (KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        return None


def maintenance(action, profile, targets, seconds, reason):
    uid = os.getuid()
    system = GUARDIAN_UNIT.exists()
    manager = '--system' if system else '--user'
    unit = window_unit(uid, profile)
    if action == 'begin':
        if not targets or not set(targets) <= MAINTENANCE_TARGETS:
            raise ValueError('select targets from cointos, scheduler, inference')
        if seconds is None or not 1 <= seconds <= 86400 or not reason or not reason.strip():
            raise ValueError('begin requires --seconds (1..86400) and --reason')
        record = {'targets': sorted(set(targets)), 'reason': reason.strip(),
                  'expires_at': time.time() + seconds}
        subprocess.run(['/usr/bin/systemd-run', manager, '--collect', '--unit', unit,
                        '--description', json.dumps(record), '--property', 'Type=exec',
                        '/usr/bin/sleep', str(seconds)], check=True)
        return record
    if targets or seconds is not None or reason is not None:
        raise ValueError('only begin accepts targets, duration and reason')
    if action == 'end':
        subprocess.run(['/usr/bin/systemctl', manager, 'stop', unit], check=True)
    elif action != 'status':
        raise ValueError('choose begin, status or end')
    return read_window(uid, profile, system)


RESTART_WINDOW_SECONDS = 120


@contextmanager
def restart_window(profile, targets, reason, seconds=RESTART_WINDOW_SECONDS):
    """Declare a bounded maintenance window for units this process restarts.

    Stopping the scheduler or the inference engine necessarily severs in-flight
    native streams; the worker records a retryable ``inference_error`` and
    resumes after restore. ``health_sidecar.runtime_failure_window`` already
    treats that transport failure as expected collateral of an approved window,
    so a planned restart that declares the window here stays quiet while any
    unplanned failure still alerts.

    An existing window is reused and never closed: only a window this call
    opened is ended, and only after the restart block completed. A failed or
    slow restart leaves the window to expire at its own deadline so recovery is
    still observed while the sidecar holds longer than usual.
    """
    targets = sorted(set(targets) & MAINTENANCE_TARGETS)
    if not targets:
        yield None
        return
    existing = read_window(os.getuid(), profile, GUARDIAN_UNIT.exists())
    if existing:
        yield existing
        return
    record = maintenance('begin', profile, targets, seconds, reason)
    completed = False
    try:
        yield record
        completed = True
    finally:
        if completed:
            try:
                maintenance('end', profile, None, None, None)
            except (OSError, subprocess.SubprocessError):
                LOG.warning('Restart maintenance window will expire on its own', exc_info=True)


def service_command(user, uid, *args):
    return ['/usr/sbin/runuser', '-u', user, '--', '/usr/bin/env',
            f'XDG_RUNTIME_DIR=/run/user/{uid}',
            f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus',
            '/usr/bin/systemctl', '--user', *args]


def reconcile(user, uid, units, run=subprocess.run, held=()):
    for unit in units:
        try:
            result = run(service_command(user, uid, 'is-active', unit),
                         capture_output=True, text=True, timeout=10)
            state = result.stdout.strip()
            if state in ('active', 'activating', 'reloading') or (unit in held and state in ('inactive', 'deactivating')):
                continue
            LOG.error('Restoring unavailable user service %s (%s)', unit, result.stdout.strip())
            run(service_command(user, uid, 'start', '--no-block', unit),
                check=True, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            LOG.exception('Cannot restore %s; continuing with other services', unit)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user', required=True)
    parser.add_argument('--profile', required=True)
    args = parser.parse_args()
    if not args.profile.replace('-', '').replace('_', '').isalnum():
        parser.error('invalid profile')
    uid = pwd.getpwnam(args.user).pw_uid
    if uid == 0:
        parser.error('service owner must be unprivileged')
    units = ['cointos-health-sidecar.service', 'cointos-messenger.service',
             'cointos-inference.service', f'cointos-scheduler@{args.profile}.service',
             f'cointos@{args.profile}.service']
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            window = read_window(uid, args.profile, system=True) or {}
            held = {service_units(args.profile)[t] for t in window.get('targets', [])}
            reconcile(args.user, uid, units, held=held)
        except (OSError, subprocess.SubprocessError):
            LOG.exception('Availability reconciliation failed; retrying')
        time.sleep(15)


if __name__ == '__main__':
    main()
