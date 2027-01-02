"""One persistent agent daemon, independent of controller lifetime.

OpenCode owns the authoritative transcript/tool records. This process owns its
private server, request admission and durable execution receipts.
"""
import argparse
from collections import OrderedDict
import contextlib
import threading
import urllib.error
import base64
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.parse

from . import worker_recovery, confinement, processes, inference_health, native_events
from . import history as retained_history, store, model, privacy, lifecycle_push
from .client import native_message_id as request_message_id, opencode as native

NATIVE_HARNESS = """Carry out the assigned task within granted scope and preserve existing work.
Your identity, goals and event-handling policy come from the supplied startup context.
Follow the completion contract in your startup instructions. If it requires a tool
to finish the job, call that tool with the actual result before ending the turn.
Otherwise use tools when they help; ordinary replies are allowed.
Do not block on interactive user questions or prompts; if clarification or external input
is genuinely needed, send an event message using the messaging tools instead.
Inside execute, tools and search are already available as globals; do not import them.
Discover tools with search({query: "what you need"}) inside execute. Read the returned
signature and call its exact tool path with its declared fields. Do not guess names
or argument shapes. Inspect each result: execute can finish while an individual
tool call failed. Report the concrete fault and recover within the assigned scope.
"""


TERMINAL_INSTANCE_STATES = ('stopped', 'deleted', 'exhausted', 'complete')
DEFAULT_CONTROL_TIMEOUT = 15
INCOMPLETE_FINISH_REASONS = (None, 'tool-calls', 'unknown', 'error', 'abort', 'cancelled')


def is_terminal_instance(instance):
    return instance['state'] in TERMINAL_INSTANCE_STATES or bool(instance.get('exhausted')) or bool(instance.get('inference_blocked'))


def retry_delay(attempts, poll_seconds, max_retry_seconds=30.0):
    base = max(0.01, float(poll_seconds))
    cap = max(base, float(max_retry_seconds))
    return min(cap, base * (2 ** min(max(int(attempts) - 1, 0), 10)))


def retry_delay_with_provider(attempts, poll_seconds, max_retry_seconds, error):
    """Honor a provider's requested wait instead of hammering an exhausted quota."""
    return max(retry_delay(attempts, poll_seconds, max_retry_seconds),
               inference_health.retry_after_seconds(error))


def _sleep_paced(root, ident, delay, poll_seconds):
    deadline = time.monotonic() + max(0.0, delay)
    step = max(0.01, float(poll_seconds))
    wake_fd, wake_db, wake_version = -1, None, None
    try:
        libc = lifecycle_push._libc()
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd >= 0:
            if libc.inotify_add_watch(fd, os.fsencode(Path(root).expanduser().resolve()), lifecycle_push._WATCH_MASK) >= 0:
                wake_fd = fd
                wake_db = sqlite3.connect((Path(root) / 'state.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)
                wake_db.row_factory = sqlite3.Row
                wake_version = wake_db.execute('PRAGMA data_version').fetchone()[0]
            else:
                os.close(fd)
    except OSError:
        pass
    try:
        while True:
            with (contextlib.nullcontext(wake_db) if wake_db is not None else contextlib.closing(store.reader(root))) as db:
                current = store.require_instance_metadata(db, ident)
                if is_terminal_instance(current):
                    return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            if wake_fd >= 0:
                wake_version = _wait_for_commit(wake_fd, wake_db, wake_version, remaining)
            else:
                time.sleep(min(step, remaining))
    finally:
        if wake_db is not None:
            with contextlib.suppress(Exception):
                wake_db.close()
        if wake_fd >= 0:
            with contextlib.suppress(OSError):
                os.close(wake_fd)


def _wait_for_commit(fd, database, version, timeout, process_fd=-1):
    deadline=None if timeout is None else time.monotonic()+timeout
    while True:
        remaining=None if deadline is None else max(0,deadline-time.monotonic())
        ready=select.select([fd]+([process_fd] if process_fd>=0 else []),[],[],remaining)[0]
        if not ready or process_fd in ready:return version
        with contextlib.suppress(BlockingIOError):
            while os.read(fd,65536):pass
        current=database.execute('PRAGMA data_version').fetchone()[0]
        if current!=version:return current
        if deadline is not None and time.monotonic()>=deadline:return version


def binary(config):
    configured = config.get('opencode_binary') or os.environ.get('COINTOS_SCHEDULER_OPENCODE')
    target = Path(configured).expanduser() if configured else Path.home() / '.opencode/bin/opencode'
    if not target.is_file():
        raise ValueError('configure opencode_binary with the actual OpenCode 2 executable')
    return str(target.resolve())


def reconcile_mcp(url, password, station):
    """Restore missing configured registrations in this station's native location."""
    configured=station.get('mcp',{})
    if not configured:return []
    query='?'+urllib.parse.urlencode({'location[directory]':station['directory']})
    catalog=native(url,password,'mcp'+query,timeout=3)
    present={item['name']:item.get('status',{}).get('status') for item in catalog['data']}
    restored=[]
    errors=[]
    for name,config in configured.items():
        if config.get('enabled') is False or config.get('disabled') is True:continue
        server=urllib.parse.quote(name,safe='')
        try:
            if name not in present:
                native(url,password,'experimental/mcp/'+server+query,{'config':config},method='PUT',timeout=3)
            elif present[name] not in ('disconnected','failed','disabled'):continue
            native(url,password,'experimental/mcp/'+server+'/connect'+query,{},timeout=3)
            restored.append(name)
        except (OSError,ValueError,KeyError) as error:
            errors.append((name,error))
    if restored:
        refreshed=native(url,password,'mcp'+query,timeout=3)
        present={item['name']:item.get('status',{}).get('status') for item in refreshed['data']}
    if errors or any(present.get(name)!='connected' for name,config in configured.items()
           if config.get('enabled') is not False and config.get('disabled') is not True):
        raise ValueError('configured MCP connection is not ready')
    return restored


MCP_CONNECT_RETRY_SECONDS = 2.0


def _connect_mcp(url, password, station, name, query, states):
    server=urllib.parse.quote(name,safe='')
    if name not in states:
        native(url,password,'experimental/mcp/'+server+query,{'config':station['mcp'][name]},method='PUT',timeout=3)
    native(url,password,'experimental/mcp/'+server+'/connect'+query,{},timeout=3)


def initialize_mcp(url, password, station, startup_seconds=30, *, required=()):
    """Await native startup connections before the first prompt captures tools.

    A required server can report ``failed`` while the service it depends on is
    still starting. Reconnecting inside the startup grace keeps that race from
    consuming the worker crash-loop budget; it is not a terminal configuration
    error until the deadline passes.
    """
    query='?'+urllib.parse.urlencode({'location[directory]':station['directory']})
    enabled={name for name,config in station.get('mcp',{}).items()
             if config.get('enabled') is not False and config.get('disabled') is not True}
    deadline=time.monotonic()+startup_seconds
    states = {}
    retry_at = 0.0
    while True:
        statuses=native(url,password,'mcp'+query,timeout=3)['data']
        states={item['name']:item.get('status',{}).get('status') for item in statuses}
        if (all(states.get(name) == 'connected' for name in required)
                and enabled <= states.keys()
                and all(states[name] not in (None, 'connecting', 'pending') for name in enabled)):
            return
        now=time.monotonic()
        if now>=deadline:break
        if required and now>=retry_at:
            retry_at=now+MCP_CONNECT_RETRY_SECONDS
            for name in required:
                if states.get(name)=='connected':continue
                try:
                    _connect_mcp(url,password,station,name,query,states)
                except (OSError,ValueError,KeyError):
                    pass
        time.sleep(.025)
    if any(states.get(name) != 'connected' for name in required):
        raise ValueError('required CointOS MCP connection did not initialize before the startup deadline')


def monitor_mcp(process, url, password, station, stop, root, ident, interval=15):
    # Metadata-only checks must not block admission or inference on a slow server.
    previous=None
    while process.poll() is None and not stop.is_set():
        try:
            reconcile_mcp(url,password,station)
            health={'state':'healthy'}
        except (OSError,ValueError,KeyError) as error:
            health={'state':'retrying','error_type':type(error).__name__}
            if isinstance(error,urllib.error.HTTPError):health['status']=error.code
        if health!=previous:
            try:
                with store.transaction(root) as db:
                    instance=store.require(db,'instances',ident)
                    instance['mcp_health']=health
                    store.put(db,'instances',ident,instance)
                    store.emit(db,ident,'mcp.health',health)
                previous=health
            except (sqlite3.Error,OSError,ValueError):
                pass  # Retry publishing the same transition after transient store failure.
        stop.wait(interval)


def _device_reads():
    """Device nodes a confined agent may read: all of /dev except shared-memory areas.

    /dev/shm holds other processes' tmpfs state (including private sessions), so a
    filesystem confinement must never grant it by granting /dev wholesale.
    """
    try:
        names = os.listdir('/dev')
    except OSError:
        return []
    return [os.path.join('/dev', name) for name in sorted(names) if name not in ('shm', 'mqueue')]


def filesystem_roots(station):
    return station.get('filesystem_roots', [station['directory']])


def relocate_native_session(directory, instance):
    """Update only this retained session's cwd while its private server is stopped."""
    database = directory / 'data/opencode/opencode.db'
    if database.exists():
        with sqlite3.connect(database.absolute().as_uri() + '?mode=rw', uri=True, timeout=30) as db:
            db.execute('UPDATE session_v2 SET directory=? WHERE id=? AND directory<>?',
                       (instance['station']['directory'], instance['session'], instance['station']['directory']))


def station_orientation(instance):
    station = instance['station']
    server = station.get('mcp', {}).get('knowledgetrees', {})
    env = server.get('environment', {})
    if (instance.get('lifetime') != 'job' or station.get('sandbox') or not station.get('knowledge', True)
            or server.get('enabled') is False or server.get('disabled')
            or not all(env.get(key) for key in ('KT_CONFIG', 'KT_MCP_PROJECT_DIR', 'KT_ACTOR'))):
        return None
    return {'kt': str(Path.home()/'.knowledge/.tools/kt'),
            **({'owner': station['released_owner_orientation']} if station.get('released_owner_orientation') else {}),
            'env': {key: env[key] for key in ('KT_CONFIG','KT_MCP_PROJECT_DIR','KT_ACTOR','KT_ACCESS_STATE_DIR','KT_GLOBAL_ROOT') if key in env},
            'root': str((Path(station.get('knowledge_project') or station['directory'])/'.knowledge').resolve())}


def settings(instance, url, credential, config, *, display_model=None):
    station = instance['station']
    servers={name:{**{key:value for key,value in item.items() if key!='enabled'},
                   **({'disabled':not item['enabled']} if 'enabled' in item else {})}
             for name,item in station.get('mcp',{}).items()}
    grant = set(station.get('tools', ['*']))
    builtins = ('shell', 'read', 'edit', 'write', 'glob', 'grep', 'webfetch', 'websearch', 'question', 'subagent', 'skill', 'todowrite')
    permissions = {'*': 'deny', **{name: 'allow' for name in grant if not name.startswith('mcp:')}}
    if station.get('mcp'):
        permissions['execute'] = 'allow'
        for name in station['mcp']:
            permissions[name + '_*'] = 'allow'
    if '*' in grant:
        permissions['*'] = 'allow'
    permissions['question'] = 'deny'
    raw_forbidden = station.get('forbidden_roots', [])
    forbidden = []
    for root in raw_forbidden:
        resolved = str(Path(root).expanduser().resolve())
        for candidate in (resolved, str(root)):
            if candidate not in forbidden:
                forbidden.append(candidate)
    if 'filesystem_roots' in station:
        external = [*station['filesystem_roots'], *station.get('read_paths', []),
                    *station.get('knowledge_read', []), *station.get('knowledge_write', [])]
        ext_rules = {pattern: 'allow' for root in external
                     for pattern in (root, str(Path(root) / '**'))}
        for root in forbidden:
            ext_rules[root] = 'deny'
            ext_rules[str(Path(root) / '**')] = 'deny'
        if ext_rules:
            permissions['external_directory'] = ext_rules
    elif forbidden:
        permissions['external_directory'] = {'*': 'allow', **{pattern: 'deny' for root in forbidden
            for pattern in (root, str(Path(root) / '**'))}}
    else:
        permissions['external_directory'] = 'allow'
    compaction_auto = instance.get('compaction', True)
    sandbox_spec = instance['station'].get('sandbox')
    if sandbox_spec:
        from . import sandbox
        grant = set(sandbox.narrow_tools(list(grant), sandbox_spec))
        servers = sandbox.narrow_mcp(servers, sandbox_spec)
    backend = config['backends'][instance['backend']]
    tools = {name: False if name == 'question' else ('*' in grant or name in grant) for name in builtins}
    websearch = {'provider': 'random'} if tools['websearch'] else False
    if backend.get('mode') == 'opencode':
        model_ref = f"{backend['provider']}/{backend['model']}"
        value = {
            'model': model_ref,
            'plugins': [str(Path(__file__).with_name('native_context_plugin'))],
            'mcp': {'servers': servers}, 'permission': permissions,
            'tools': tools, 'websearch': websearch,
            'compaction': {'auto': compaction_auto}, 'autoupdate': False, 'share': 'disabled',
            'agents': {'build': {'system': NATIVE_HARNESS}, 'compaction': {'model': model_ref}},
        }
        if isinstance(backend.get('provider_config'), dict):
            value['providers'] = {backend['provider']: backend['provider_config']}
        return value
    value = {'model': 'runtime/default', 'providers': {'runtime': {
        **({'name': config.get('local_provider_name') or 'local'} if backend.get('location') == 'local' else {}),
        'package': '@opencode/ai/providers/openai-compatible',
        'settings': {'baseURL': url + '/v1', 'apiKey': credential, 'timeout': False, 'headerTimeout': False, 'chunkTimeout': False},
        'models': {'default': {'name': display_model or backend.get('model') or instance['backend'], 'limit': {
            'context': backend.get('context', 131072),
            'output': backend.get('output', 32768)}}}}},
        'mcp': {'servers': servers}, 'permission': permissions,
        'tools': tools, 'websearch': websearch,
        'compaction': {'auto': compaction_auto}, 'autoupdate': False, 'share': 'disabled'}
    models = value['providers']['runtime']['models']
    models['compaction'] = {**models['default'], 'name': 'Runtime compaction',
                            'body': {'runtime_purpose': 'compaction'}}
    value['agents'] = {'build': {'system': NATIVE_HARNESS},
                       'compaction': {'model': 'runtime/compaction'}}
    if station_orientation(instance):
        value['plugins'] = [str(Path(__file__).with_name('native_context_plugin'))]
    return value


def session_model(config, instance):
    backend = config['backends'][instance['backend']]
    if backend.get('mode') == 'opencode':
        return {'providerID': backend['provider'], 'id': backend['model']}
    return {'providerID': 'runtime', 'id': 'default'}


_MAX_TMPDIR_BYTES = 50  # leaves >= 58 bytes under Linux's 108-byte sockaddr_un.sun_path


def _ensure_private_dir(base):
    """Ensure base is a real directory (not a symlink), owned by current UID, mode 0700."""
    import stat
    uid = os.getuid()
    try:
        try:
            st = os.lstat(base)
        except FileNotFoundError:
            os.mkdir(base, 0o700)
            st = os.lstat(base)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
            return False
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(base, 0o700)
            st = os.lstat(base)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or stat.S_IMODE(st.st_mode) != 0o700:
                return False
        return os.access(base, os.W_OK | os.X_OK)
    except OSError:
        return False


def instance_tmpdir(directory):
    """Return a short per-instance TMPDIR symlink under a verified 0700 dir pointing to directory/tmp."""
    import hashlib
    target = Path(directory).resolve() / 'tmp'
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if len(str(target).encode('utf-8')) <= _MAX_TMPDIR_BYTES:
        return target
    tag = hashlib.sha256(str(target).encode('utf-8')).hexdigest()[:12]
    candidates = []
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if runtime and Path(runtime).is_dir():
        candidates.append(Path(runtime) / 'ctmp')
    candidates.append(Path(f'/tmp/ctmp-{os.getuid()}'))
    for base in candidates:
        link = base / tag
        if len(str(link).encode('utf-8')) > _MAX_TMPDIR_BYTES:
            continue
        if not _ensure_private_dir(base):
            continue
        try:
            if link.is_symlink():
                if Path(os.readlink(link)) == target:
                    return link
                link.unlink()
            elif link.exists():
                continue
            link.symlink_to(target)
            return link
        except OSError:
            continue
    return target


def cleanup_instance_tmpdir(directory):
    """Remove the short TMPDIR symlink for a purged instance directory."""
    import hashlib
    target = Path(directory).resolve() / 'tmp'
    tag = hashlib.sha256(str(target).encode()).hexdigest()[:12]
    for candidate_base in (
        Path(os.environ['XDG_RUNTIME_DIR']) / 'ctmp' if os.environ.get('XDG_RUNTIME_DIR') else None,
        Path(f'/tmp/ctmp-{os.getuid()}'),
    ):
        if candidate_base is None:
            continue
        link = candidate_base / tag
        try:
            if link.is_symlink() and Path(os.readlink(link)) == target:
                link.unlink()
        except OSError:
            pass


def environment(directory, instance, config):
    env = dict(os.environ)
    for backend in config['backends'].values():
        if backend.get('api_key_env'):
            env.pop(backend['api_key_env'], None)
    for name in ('COINTOS_AGENT', 'COINTOS_TASK_ID', 'COINTOS_CONFIG', 'COINTOS_STATE', 'OPENCODE_SERVER',
                 'KT_ACTOR', 'KT_CONFIG', 'KT_GLOBAL_ROOT', 'KT_ACCESS_STATE_DIR'):
        env.pop(name, None)
    kt_server = instance['station'].get('mcp', {}).get('knowledgetrees', {})
    if (instance['station'].get('knowledge', True)
            and not instance['station'].get('sandbox')
            and kt_server.get('enabled') is not False and not kt_server.get('disabled')):
        kt_env = kt_server.get('environment') or {}
        for key in ('KT_ACTOR', 'KT_CONFIG', 'KT_GLOBAL_ROOT', 'KT_ACCESS_STATE_DIR'):
            if kt_env.get(key):
                env[key] = kt_env[key]
    selected = config['backends'][instance['backend']]
    orientation = station_orientation(instance)
    if orientation:
        env['COINTOS_STATION_ORIENTATION'] = json.dumps(orientation)
    else:
        env.pop('COINTOS_STATION_ORIENTATION', None)
    env.pop('COINTOS_OPENAI_LEASE_DIR', None)
    env.pop('COINTOS_OPENAI_LEASE_ID', None)
    tmpdir = '/tmp' if instance['station'].get('sandbox') else str(instance_tmpdir(directory))
    env.update(OPENCODE_CONFIG=str(directory / 'opencode.json'), OPENCODE_PASSWORD=(directory / 'password').read_text(),
        PWD=instance['station']['directory'], PYTHONDONTWRITEBYTECODE='1', TMPDIR=tmpdir,
        OPENCODE_DISABLE_CLAUDE_CODE_SKILLS='1', OPENCODE_EXPERIMENTAL_DISABLE_FILEWATCHER='1',
        OPENCODE_CONFIG_PROJECT_DISABLE='1')
    if selected.get('mode') == 'opencode':
        env['COINTOS_NATIVE_CONTEXT'] = str(directory / 'native-context.json')
    else:
        env.pop('COINTOS_NATIVE_CONTEXT', None)
    if selected.get('mode') != 'opencode':
        env.update(OPENCODE_DISABLE_MODELS_FETCH='1', OPENCODE_MODELS_PATH=str(directory / 'models.json'))
    else:
        env.pop('OPENCODE_MODELS_PATH', None)
    for variable, child in [('XDG_DATA_HOME', 'data'), ('XDG_CONFIG_HOME', 'config'), ('XDG_STATE_HOME', 'state'), ('XDG_CACHE_HOME', 'cache')]:
        env[variable] = str(directory / child)
        (directory / child).mkdir(exist_ok=True)
    if instance['station'].get('sandbox'):
        from . import sandbox
        env = sandbox.scrubbed_env(env, instance['station']['directory'])
    return env


def runtime_model_label(backend):
    if backend.get('location') == 'local' and backend.get('mode') != 'opencode':
        from .provider_budget import observe_local_models
        reported = observe_local_models(backend).get('models', [])
        if len(reported) == 1:
            return reported[0].get('display_name') or reported[0]['id']
    return backend.get('model')



def launch(directory, instance, config, url, credential):
    (directory / 'tmp').mkdir(exist_ok=True)
    if not (directory / 'password').exists():
        store.atomic_json(directory / 'models.json', {})
        fd = os.open(directory / 'password', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_urlsafe(32))
    if instance.get('session'):
        relocate_native_session(directory, instance)
    display_model = runtime_model_label(config['backends'][instance['backend']])
    store.atomic_json(directory / 'opencode.json',
                      settings(instance, url, credential, config, display_model=display_model))
    env = environment(directory, instance, config)
    executable = binary(config)
    station = instance['station']
    from . import openai_lease
    backend = config['backends'][instance['backend']]
    row = openai_lease.account(backend)
    server = None
    if row:
        prior = instance.get('credential_lease') or instance.get('credential_sync') or {}
        if prior.get('provider') == 'openai' and prior.get('id') != row['id']:
            raise ValueError('Selected OpenAI credential changed')
        db_path = directory / 'data/opencode/opencode.db'
        # Built-in provider startup runs before configured plugins. Give it
        # usable access until our plugin replaces the native refresh method.
        bootstrap = openai_lease.access(backend, row['id'], config, executable)
        if not db_path.exists():
            with tempfile.TemporaryDirectory(prefix='cointos-native-bootstrap-') as tmp:
                clean_env = {**env, 'OPENCODE_CONFIG': str(Path(tmp) / 'opencode.json'),
                             'OPENCODE_CONFIG_CONTENT': '{}', 'XDG_CONFIG_HOME': tmp}
                Path(clean_env['OPENCODE_CONFIG']).write_text('{}')
                subprocess.run([executable, '--standalone', 'models'], cwd=tmp, env=clean_env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, check=True)
        row = {**row, 'value': json.dumps(bootstrap)}
        openai_lease.seed(db_path, row)
        env.update(COINTOS_OPENAI_LEASE_ID=row['id'],
                   COINTOS_OPENAI_LEASE_DIR='/state' if station.get('sandbox') else str(directory))
    base_command = [executable, 'serve', '--hostname', '127.0.0.1', '--port', '0']
    forbidden = station.get('forbidden_roots', [])
    sandbox_spec = station.get('sandbox')
    if sandbox_spec:
        from . import sandbox
        validated_sb = sandbox.validate(sandbox_spec)
        if validated_sb['mode'] == 'container':
            command = sandbox.container_command(validated_sb, station['directory'], directory, base_command,
                                                container_name=f"cointos-sb-{instance['id'][:24]}", env=env)
        else:
            ro_binds = (str(Path(executable).parent), str(Path(__file__).resolve().parents[1]), sys.prefix)
            command = sandbox.bwrap_airgap_command(validated_sb, station['directory'], directory, base_command, ro_binds=ro_binds)
    elif 'filesystem_roots' in station:
        roots = station['filesystem_roots']
        tmpdir_parent = str(Path(env['TMPDIR']).parent) if env.get('TMPDIR') else None
        writes = [*roots, str(directory), '/dev/null', *station.get('knowledge_write', [])]
        read_trees = [*roots, str(directory), str(Path(executable).parent),
                      str(Path(__file__).resolve().parents[1]), sys.prefix,
                      *([tmpdir_parent] if tmpdir_parent and tmpdir_parent not in ('/', '/tmp') and Path(tmpdir_parent).exists() else []),
                      *station.get('knowledge_read', []), *station.get('read_paths', []),
                      *[p for p in ('/usr', '/bin', '/sbin', '/lib', '/lib64', '/etc', '/sys') if Path(p).exists()],
                      *_device_reads()]
        proc_files = [path for path in ('/proc/meminfo', '/proc/cpuinfo', '/proc/self/stat', '/proc/self/status', '/proc/self/maps', '/proc/self/smaps_rollup', '/proc/self/cgroup', '/proc/sys/kernel/random/boot_id') if Path(path).exists()]
        env['COINTOS_SCHEDULER_READ_PATHS'] = json.dumps({'trees': read_trees, 'files': proc_files})
        command = [sys.executable, '-m', 'cointos_scheduler.confinement', json.dumps(writes), *base_command]
        if forbidden:
            command = confinement.bwrap_command(forbidden, command, cwd=station['directory'])
    else:
        env.pop('COINTOS_SCHEDULER_READ_PATHS', None)
        command = confinement.bwrap_command(forbidden, base_command, cwd=station['directory']) if forbidden else base_command
    private_log = not privacy.diagnostics(instance)
    log_path = directory / 'server.log'
    log = log_path.open('ab') if not private_log else subprocess.PIPE
    offset = log_path.stat().st_size if not private_log else 0
    if row:
        server = openai_lease.listener(directory, backend, row['id'], config, executable)
    try:
        process = subprocess.Popen(processes.worker_child(command), cwd=station['directory'], env=env,
                                   stdout=log, stderr=subprocess.STDOUT if private_log else log)
    except BaseException:
        if server:
            server.server_close()
        raise
    if server:
        process.lease_server = server
        openai_lease.serve(server, process, backend, row['id'], db_path)
    if not private_log:
        log.close()
    buffer = []
    if private_log:
        def drain():
            for line in iter(process.stdout.readline, b''):
                text = line.decode(errors='replace')
                if 'server listening on ' in text:
                    buffer.append(text)
        threading.Thread(target=drain, daemon=True).start()
    deadline = time.monotonic() + config.get('startup_seconds', 30)
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('private OpenCode server exited; inspect its isolated server.log')
        text = ''.join(buffer) if private_log else log_path.read_bytes()[offset:].decode(errors='replace')
        matches = re.findall(r'(?:opencode )?server listening on (http://127\.0\.0\.1:\d+)', text)
        if matches:
            return process, matches[-1], env
        time.sleep(0.05)
    processes.stop(process.pid,process=process)
    raise RuntimeError('private OpenCode server startup timed out')


def process_start_time():
    try:
        return Path('/proc/self/stat').read_text().split(') ', 1)[1].split()[19]
    except (OSError, IndexError):
        return '0'


def native_turn_error(messages):
    """Read the latest execution outcome, including native idle error records."""
    for item in reversed(messages):
        if item.get('error'):
            return item['error']
        if item.get('type') in ('assistant', 'user'):
            return None
    return None


def interrupted(history):
    users = [index for index, item in enumerate(history) if item.get('type') == 'user']
    if not users:
        return False
    assistants = [item for item in history[users[-1] + 1:] if item.get('type') == 'assistant']
    return not assistants or assistants[-1].get('finish') in INCOMPLETE_FINISH_REASONS or bool(native_turn_error(history[users[-1] + 1:]))


def unusable_first_response(messages, request):
    """Prove no assistant output or tool attempt precedes a fresh input's error."""
    users = [item for item in messages if item.get('type') == 'user']
    if len(users) > 1 or users and users[0].get('id') != request_message_id(request['id']):return False
    for item in messages:
        if item.get('type') in ('user', 'system', 'model-switched', 'idle'):continue
        if item.get('type') != 'assistant':return False
        if any(item.get(key) for key in ('text', 'reasoning', 'tool_calls', 'toolCalls')):return False
        for part in item.get('content', []):
            if not isinstance(part, dict) or part.get('type') not in ('text', 'reasoning') or part.get('text') or part.get('reasoning'):return False
        if item.get('parts'):return False
        if not item.get('error'):return False
    return True


def is_terminal_context_exhausted(turn):
    # Native failures can be recorded on idle rather than on an assistant.
    return model.is_context_error(native_turn_error(turn))


def reconcile_native_request(messages, request):
    """Classify a request against canonical native session history.

    Returns (status, tail_messages) where status is one of:
    - 'complete': prompt is in native history and its turn already finished cleanly
    - 'exhausted': prompt is in native history and hit terminal context exhaustion
    - 'interrupted': prompt is in native history and needs explicit native resume
    - 'missing': prompt never reached native history and must be submitted via /prompt
    """
    msg_id = request_message_id(request['id'])
    idx = next((i for i, item in enumerate(messages)
                if item.get('type') == 'user' and item.get('id') == msg_id), None)
    if idx is not None:
        next_user = next((i for i in range(idx + 1, len(messages))
                          if messages[i].get('type') == 'user'), None)
        if next_user is not None:
            segment = messages[idx + 1:next_user]
            if is_terminal_context_exhausted(segment):
                return 'exhausted', segment
            seg_assistants = [item for item in segment if item.get('type') == 'assistant']
            if seg_assistants:
                last_seg = seg_assistants[-1]
                if not (last_seg.get('finish') in INCOMPLETE_FINISH_REASONS or bool(last_seg.get('error'))):
                    return 'complete', segment
        sub = messages[idx:]
        last_user = max(i for i, item in enumerate(sub) if item.get('type') == 'user')
        tail = sub[last_user + 1:]
        if is_terminal_context_exhausted(tail):
            return 'exhausted', tail
        if interrupted(sub):
            return 'interrupted', tail
        return 'complete', tail

    # Fallback only when recovering against minimal histories without message IDs.
    if request.get('recovery') and not any(item.get('id') for item in messages if item.get('type') == 'user'):
        users = [i for i, item in enumerate(messages) if item.get('type') == 'user']
        if users:
            tail = messages[users[-1] + 1:]
            if is_terminal_context_exhausted(tail):
                return 'exhausted', tail
            if interrupted(messages):
                return 'interrupted', tail
            last_msg = messages[users[-1]]
            if (last_msg.get('text') or last_msg.get('content')) == request.get('text'):
                return 'complete', tail
    return 'missing', []


def viewer_messages(url, password, session, limit=100):
    """Read chronological native messages including the assistant still executing."""
    path = 'session/' + session + '/message?limit=' + str(limit)
    query = '&order=asc'
    messages = []
    while True:
        page = native(url, password, path + query, timeout=3)
        batch = page['data']
        if not batch:
            return messages
        messages.extend(batch)
        cursor = (page.get('cursor') or {}).get('next')
        if len(batch) < limit or not cursor:
            return messages
        # OpenCode encodes order in the cursor and rejects an explicit order here.
        following = '&cursor=' + urllib.parse.quote(cursor, safe='')
        if query == following:
            raise ValueError('Native transcript cursor did not advance')
        query = following


def persist_transcript(root, ident, server_url, password, session):
    try:
        data = native(server_url, password, 'experimental/session/' + session + '/export')
        transcript = {'format': 'opencode.projected.v1', 'data': data['data']}
        store.atomic_json(root / 'instances' / ident / 'transcript.json', transcript)
        with store.transaction(root) as db:
            store.put(db, 'transcripts', ident, transcript)
        return transcript
    except Exception:
        return None


def export_retained(root, instance, config, url, credential, *, live=False):
    """Read canonical stopped native state without creating a transcript snapshot."""
    directory = Path(root) / 'instances' / instance['id']
    with (directory / 'owner.lock').open('a+') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        process, server_url, _ = launch(directory, instance, config, url, credential)
        try:
            password = (directory / 'password').read_text()
            if live:
                messages = viewer_messages(server_url, password, instance['session'])
                return {'format': 'opencode.projected.v1', 'data': {'messages': messages}}
            data = native(server_url, password, 'experimental/session/' + instance['session'] + '/export')
            return {'format': 'opencode.projected.v1', 'data': data['data']}
        finally:
            processes.stop(process.pid,process=process)


def history(url, password, session):
    return native(url, password, 'experimental/session/' + session + '/export', timeout=DEFAULT_CONTROL_TIMEOUT)['data']['messages']


def _commit_native_admission(db, ident, request):
    # Native deterministic message IDs can acknowledge an already-admitted input.
    # Such a replay must not masquerade as a new context injection during recovery.
    request.setdefault('admitted_at',time.time())
    store.put(db,'requests',request['id'],request)
    instance=store.require(db,'instances',ident)
    if request['id'] not in instance.get('wait_after_requests',[]):
        for key in ('awaiting_event','blocking_wait','wait_after_requests'):
            instance.pop(key,None)
        store.put(db,'instances',ident,instance)


def record_native_admission(root, ident, request_id):
    with store.transaction(root) as db:
        _commit_native_admission(db,ident,store.require(db,'requests',request_id))


def cancel_unattended_forms(url, password, session):
    """Return native tool calls to the agent instead of awaiting an absent human."""
    path='session/'+urllib.parse.quote(session,safe='')+'/form'
    forms=native(url,password,path,timeout=3)['data']
    cancelled=[]
    for form in forms:
        if form.get('state',{}).get('status','pending')!='pending':continue
        native(url,password,path+'/'+urllib.parse.quote(form['id'],safe='')+'?'+urllib.parse.urlencode({
            'message':'This agent runs unattended. Use event messaging for needed clarification; do not wait on terminal input.'}),
            method='DELETE',timeout=3)
        cancelled.append(form['id'])
    return cancelled


def _abort_stalled_native(server_url, password, session, waiter, process, *, abort_fn=None, grace_seconds=5.0):
    """Unwind a wedged native session via OpenCode V2 session interrupt first, then terminate the daemon if still stuck."""
    try:
        if abort_fn is not None:
            abort_fn(server_url, password, session)
        else:
            native(server_url, password, 'session/' + session + '/interrupt', {}, timeout=DEFAULT_CONTROL_TIMEOUT)
    except Exception:
        pass
    if waiter is not None:
        waiter.join(grace_seconds)
    if (waiter is not None and waiter.is_alive()) and process is not None and process.poll() is None:
        with contextlib.suppress(OSError):
            process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            process.wait(timeout=3)
        if process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                process.wait(timeout=3)
        waiter.join(2.0)


def _record_stall_abort(root, ident, request_id, abort_seconds, max_recoveries):
    """Increment durable stall_recoveries and return (terminal, error_message)."""
    with store.transaction(root) as db:
        current = store.require(db, 'requests', request_id)
        recoveries = int(current.get('stall_recoveries', 0)) + 1
        current['stall_recoveries'] = recoveries
        store.put(db, 'requests', request_id, current)
    if recoveries <= max_recoveries:
        return False, f'native session stalled without progress for {int(abort_seconds)}s (recovery {recoveries}/{max_recoveries})'
    return True, f'stall_timeout: native session stalled without progress past hard limit ({int(abort_seconds)}s x {recoveries})'


def recover(url, password, session):
    retained = history(url,password,session)
    if not interrupted(retained):
        return
    # The durable inference_blocked gate controls automatic retry. An explicit
    # resume after credentials are repaired must be allowed past the old error.
    authorization=base64.b64encode(('opencode:'+password).encode()).decode()
    request=urllib.request.Request(url+'/api/event',headers={'Authorization':'Basic '+authorization})
    # Follow this execution's terminal event, not a snapshot of the previous failed turn.
    with urllib.request.urlopen(request,timeout=None) as stream:
        for line in stream:
            if line.startswith(b'data:'):break
        native(url,password,'session/'+session+'/synthetic',{
            'text':'Continue the interrupted turn.','description':'Runtime recovery','resume':True},
            timeout=DEFAULT_CONTROL_TIMEOUT)
        for line in stream:
            if not line.startswith(b'data:'):continue
            event=json.loads(line[5:])
            if event.get('data',{}).get('sessionID')!=session:continue
            if event['type']=='session.execution.succeeded':return
            if event['type'] in ('session.execution.failed','session.execution.interrupted'):
                _, error = native_events.event_failure(event)
                if error:
                    raise RuntimeError(store.canonical(error))
                # event_failure() yields no error only for a deliberate
                # interruption, so this wait can only end here when the
                # followed turn was cancelled (session revert or operator
                # stop). Preserve that classification instead of reporting a
                # generic failure that marks a healthy backend unavailable.
                cancellation=(event.get('data') or {}).get('reason') or 'runtime'
                raise RuntimeError(f'Step interrupted ({cancellation}): native recovery did not finish; retained work will retry')
    raise RuntimeError('native recovery connection ended before completion')


_SEEN_NATIVE_EVENTS = OrderedDict()
_SEEN_NATIVE_EVENTS_MAX = 4096
_SEEN_NATIVE_LOCK = threading.Lock()


def _mark_native_event_seen(cache_key):
    """In-memory bounded dedup so native SSE deltas never write millions of SQLite rows."""
    with _SEEN_NATIVE_LOCK:
        if cache_key in _SEEN_NATIVE_EVENTS:
            _SEEN_NATIVE_EVENTS.move_to_end(cache_key)
            return True
        _SEEN_NATIVE_EVENTS[cache_key] = True
        while len(_SEEN_NATIVE_EVENTS) > _SEEN_NATIVE_EVENTS_MAX:
            _SEEN_NATIVE_EVENTS.popitem(last=False)
        return False


def apply_native_event(root, ident, session, event):
    """Persist one observed native event; return 'stop' when the worker is gone.

    A contended writer can raise `sqlite3.OperationalError: database is locked`
    even after the connection timeout. Losing one receipt is recoverable because
    the next delta arrives within seconds; losing this thread is not. An uncaught
    lock previously ended observation for the rest of the worker's life, which
    suppressed stream receipts and made long productive turns look hung to the
    health sidecar.
    """
    event_session, native_error = native_events.event_failure(event)
    if not event_session:
        return 'ok'
    key = event.get('id')
    if key and _mark_native_event_seen((str(root), ident, key)):
        return 'ok'
    for attempt in range(3):
        try:
            with store.transaction(root) as db:
                current = store.get(db, 'instances', ident)
                if not current:
                    return 'stop'
                if event_session != (current.get('session') or session):
                    return 'ok'
                inference_health.record_stream_progress(db, current, event, min_interval=1)
                # Avoid even an ignored AUTOINCREMENT insert for hot deltas.
                if event.get('type') in inference_health.STREAM_PROGRESS_TYPES and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='suppress_stream_log'"
                ).fetchone():
                    return 'ok'
                if native_error:
                    native_events.failure(db, current, native_error, request=current.get('active_request'),
                                          native_type=event.get('type') if event.get('type') in ('session.error', 'session.execution.failed', 'message.updated', 'session.message.updated') else 'native.error',
                                          message=(event.get('data', {}).get('info') or {}).get('id'))
                else:
                    native_events.inbox_delivered(db, current, event)
                    native_events.turn_complete(db, current, event)
                if privacy.diagnostics(current):
                    store.emit(db, ident, 'output', {'request': current.get('active_request'), 'output': event})
            return 'ok'
        except sqlite3.Error as error:
            if attempt == 2:
                print(f'cointos_scheduler.worker: native observation skipped ({ident}): {error}', file=sys.stderr)
            else:
                time.sleep(0.5)
    return 'ok'


def _recent_delta(db, ident, event, cache):
    """Skip the write lock only for an already recorded, suppressed delta."""
    if event.get('type') not in inference_health.DELTA_PROGRESS_TYPES:
        return False
    data = event.get('data')
    session = data.get('sessionID') if isinstance(data, dict) else None
    if not session:
        return False
    version = db.execute('PRAGMA data_version').fetchone()[0]
    if cache.get('version') != version:
        row = db.execute("""
            SELECT json_extract(p.body,'$.session'), json_extract(p.body,'$.at')
            FROM records p JOIN records i ON i.kind='instances' AND i.id=p.id
            WHERE p.kind='native_progress' AND p.id=?
              AND json_extract(i.body,'$.session')=json_extract(p.body,'$.session')
              AND json_extract(i.body,'$.active_request') IS json_extract(p.body,'$.request')
              AND EXISTS (SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='suppress_stream_log')
        """, (ident,)).fetchone()
        cache.update(version=version, receipt=row)
    receipt = cache['receipt']
    return bool(receipt and receipt[0] == session and isinstance(receipt[1], (int, float))
                and 0 <= time.time() - receipt[1] < 1)


def observe(root, ident, url, password, session=None):
    authorization = base64.b64encode(('opencode:' + password).encode()).decode()
    request = urllib.request.Request(url + '/api/event', headers={'Authorization': 'Basic ' + authorization})
    try:
        cache = {}
        with urllib.request.urlopen(request, timeout=None) as response, contextlib.ExitStack() as stack:
            db = None
            with contextlib.suppress(sqlite3.Error):
                db = stack.enter_context(contextlib.closing(store.reader(root)))
            for line in response:
                if not line.startswith(b'data:'):
                    continue
                event = json.loads(line[5:])
                with contextlib.suppress(sqlite3.OperationalError):
                    if db is not None and _recent_delta(db, ident, event, cache):
                        continue
                if apply_native_event(root, ident, session, event) == 'stop':
                    return
    except (OSError, ValueError):
        # Completion is reconciled against the native session export, never this observer alone.
        return


def prepare_native_context(directory, request, backend):
    """Publish prepared instructions before admitting a direct-provider prompt."""
    if backend.get('mode') != 'opencode' or request.get('context') is None:
        return
    from . import context
    packet = context.validate(request['context'])
    store.atomic_json(Path(directory) / 'native-context.json',
                      {'version': 1, 'instructions': packet.get('instructions', '')})


def seed_native_history(server_url, password, instance, request, backend, config=None):
    """Import bounded context.history as native user/assistant messages on an empty direct-provider session."""
    if backend.get('mode') != 'opencode' or request.get('context') is None:
        return False
    from . import context
    packet = context.validate(request['context'])
    items = packet.get('history') or []
    if not items:
        return False
    existing = history(server_url, password, instance['session'])
    if any(m.get('type') in ('user', 'assistant') for m in existing):
        return False
    projected = retained_history.projection({'format': 'openai-text.v1', 'messages': items}, instance)
    try:
        native(server_url, password, 'session/' + instance['session'], method='DELETE', timeout=DEFAULT_CONTROL_TIMEOUT)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
    native(server_url, password, 'experimental/session/import', projected, timeout=DEFAULT_CONTROL_TIMEOUT)
    target_model = session_model(config, instance) if config is not None else {'providerID': 'runtime', 'id': 'default'}
    native(server_url, password, 'session/' + instance['session'] + '/model',
           {'model': target_model}, timeout=DEFAULT_CONTROL_TIMEOUT)
    return True


def admit_and_inject(root, ident, url, password, session, active_injected):
    injected_count = 0
    with contextlib.closing(store.reader(root)) as db:
        instance = store.require_instance_metadata(db, ident)
        if instance['state'] == 'paused' or is_terminal_instance(instance):
            return 0
        queued_injections = store.queued_injections(db,ident)
    for injection in queued_injections:
        try:
            native(url, password, 'session/' + session + '/prompt', {
                'id': request_message_id(injection['id']),
                'text': injection['text'],
                'resume': True,
                'delivery': 'steer'
            }, timeout=DEFAULT_CONTROL_TIMEOUT)
        except Exception:
            # Leave queued in durable store so it is retried on the next poll or turn.
            break
        with store.transaction(root) as db:
            current = store.require(db, 'requests', injection['id'])
            if current['state'] == 'queued':
                current['state'] = 'running'
                if current.get('native_inbox') != 'delivered':
                    current['native_inbox'] = 'enqueued'
                _commit_native_admission(db,ident,current)
                store.emit(db, ident, 'request.running', {'id': injection['id']})
                active_injected.append(injection['id'])
                injected_count += 1
    return injected_count


def recover_with_input_admission(root, ident, url, password, session, active_injected, process, poll_seconds,
                                 wake_fd=-1, wake_database=None):
    """Keep incoming events admissible while native recovery waits for completion."""
    done_r, done_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    outcome = []
    def run():
        try:
            recover(url, password, session)
            outcome.append(None)
        except Exception as error:
            outcome.append(error)
        finally:
            os.close(done_w)
    recovery = threading.Thread(target=run, daemon=True)
    try:
        recovery.start()
        version = wake_database.execute('PRAGMA data_version').fetchone()[0] if wake_fd >= 0 else None
        while recovery.is_alive() and process.poll() is None:
            with contextlib.suppress(OSError,ValueError,KeyError):
                cancel_unattended_forms(url,password,session)
            admit_and_inject(root, ident, url, password, session, active_injected)
            if wake_fd < 0:
                recovery.join(poll_seconds)
            else:
                # A commit or recovery completion wakes immediately. Retry
                # failed native admission on the one-second form check.
                version = _wait_for_commit(wake_fd, wake_database, version, 1.0, done_r)
    finally:
        os.close(done_r)
    if not outcome:
        raise RuntimeError('native recovery interrupted before completion')
    if outcome[0] is not None:
        raise outcome[0]


def _setup_native_session(root, ident, instance, server_url, password, config=None, lease_id=None):
    if config is not None:
        backend = config['backends'][instance['backend']]
        if backend.get('mode') == 'opencode' and backend.get('source_db'):
            from . import discovery
            worker_db = root / 'instances' / ident / 'data/opencode/opencode.db'
            if lease_id:
                from . import openai_lease
                row = openai_lease.account(backend)
                if not row or row['id'] != lease_id:
                    raise ValueError('Selected OpenAI credential changed')
                sync = {'id': lease_id, 'source_db': backend['source_db'], 'provider': 'openai'}
            else:
                sync = discovery.credential_baseline(backend['source_db'], backend['provider'])
                credential_id = (sync or {}).get('id')
                discovery.sync_credential(
                    backend['source_db'], worker_db, backend['provider'], credential_id=credential_id
                )
            with store.transaction(root) as db:
                current = store.require(db, 'instances', ident)
                current.pop('credential_lease', None)
                current.pop('credential_sync', None)
                if sync:
                    key = 'credential_lease' if lease_id else 'credential_sync'
                    current[key] = {**sync, 'worker_db': str(worker_db)}
                store.put(db, 'instances', ident, current)
    try:
        native(server_url, password, 'session/' + instance['session'], timeout=DEFAULT_CONTROL_TIMEOUT)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        if instance.get('history'):
            projected = retained_history.projection(instance['history'], instance)
            native(server_url, password, 'experimental/session/import', projected, timeout=DEFAULT_CONTROL_TIMEOUT)
        else:
            native(server_url, password, 'session', {'id': instance['session'], 'title': instance.get('title', ident),
                                                 'directory': instance['station']['directory']}, timeout=DEFAULT_CONTROL_TIMEOUT)
    if instance.get('history') and not instance.get('history_imported'):
        expected = retained_history.projection(instance['history'], instance)['messages']
        actual = history(server_url, password, instance['session'])
        if actual[:len(expected)] != expected:
            raise ValueError('native history import changed retained messages')
        with store.transaction(root) as db:
            current = store.require(db, 'instances', ident)
            current['history_imported'] = store.digest(instance['history'])
            current.pop('history', None)
            store.put(db, 'instances', ident, current)
    target_model = session_model(config, instance) if config is not None else {'providerID': 'runtime', 'id': 'default'}
    native(server_url, password, 'session/' + instance['session'] + '/model', {
        'model': target_model}, timeout=DEFAULT_CONTROL_TIMEOUT)
    with store.transaction(root) as db:
        current = store.require(db, 'instances', ident)
        current['compaction_applied'] = instance.get('compaction', True)
        store.put(db, 'instances', ident, current)


def _reconcile_credentials(root, ident):
    """Publish a stopped worker's refreshed credential only when canonical is unchanged."""
    try:
        with contextlib.closing(store.reader(root)) as db:
            current = store.require(db, 'instances', ident)
        sync = current.get('credential_sync')
        if not sync:
            return
        from . import discovery
        outcome = discovery.reconcile_credential(
            sync['source_db'], sync['worker_db'], sync['provider'], sync,
            credential_id=sync.get('id'),
        )
        with store.transaction(root) as db:
            current = store.require(db, 'instances', ident)
            current['credential_reconcile'] = outcome
            store.put(db, 'instances', ident, current)
    except Exception:
        # Credential reconciliation is best-effort; it must never block teardown.
        pass


def retry_native_credentials(root, ident, request_id, config, rejected_access=None):
    """Recover the retained input only after obtaining a different credential."""
    from . import discovery
    for _ in range(2):
        with store.transaction(root) as db:
            instance = store.require(db, 'instances', ident)
            pending = store.require(db, 'requests', request_id)
            if instance['state'] in ('paused', 'stopped', 'deleted', 'complete', 'exhausted') or pending['state'] in ('cancelled', 'complete', 'exhausted'):
                return False
            attempts = pending.get('credential_refresh_attempts', 0)
            lease = instance.get('credential_lease')
            sync = lease or instance.get('credential_sync') or {}
            backend_name = instance['backend']
            backend = config['backends'][backend_name]
            if (attempts >= 2 or not sync.get('id') or not sync.get('worker_db')
                    or sync.get('source_db') != backend.get('source_db')
                    or sync.get('provider') != 'openai' or backend.get('provider') != 'openai'):
                return False
            pending['credential_refresh_attempts'] = attempts + 1
            store.put(db, 'requests', request_id, pending)
        if attempts:
            time.sleep(0.5)
        try:
            if lease:
                from . import openai_lease
                changed = openai_lease.renew_rejected(backend, sync['id'], rejected_access, config, binary(config))
            else:
                changed = discovery.sync_credential(sync['source_db'], sync['worker_db'], 'openai', credential_id=sync['id'])
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, sqlite3.Error):
            return False
        if not changed:
            continue
        with store.transaction(root) as db:
            instance = store.require(db, 'instances', ident)
            pending = store.require(db, 'requests', request_id)
            if (instance['state'] in ('paused', 'stopped', 'deleted', 'complete', 'exhausted')
                    or pending['state'] in ('cancelled', 'complete', 'exhausted') or instance['backend'] != backend_name):
                return False
            instance.pop('inference_blocked', None)
            instance['state'] = 'idle'
            pending.update(state='interrupted', recovery=True)
            for key in ('inference_failure', 'last_error', 'retry_at', 'completed_at'):
                pending.pop(key, None)
            store.put(db, 'instances', ident, instance)
            store.put(db, 'requests', request_id, pending)
            store.emit(db, ident, 'credential.retry', {'id': request_id, 'attempt': attempts + 1})
        return True
    return False


def work(root, ident):
    directory = root / 'instances' / ident
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    owner = (directory / 'owner.lock').open('a+')
    try:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        owner.close()
        return

    wake_fd = -1
    wake_database=None
    try:
        # Subscribe before reading retained input state, so idle admission cannot be lost.
        libc = lifecycle_push._libc()
        wake_fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if wake_fd >= 0 and libc.inotify_add_watch(wake_fd, os.fsencode(root), lifecycle_push._WATCH_MASK) < 0:
            os.close(wake_fd);wake_fd = -1
        wake_database=sqlite3.connect((root/'state.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)
        wake_database.row_factory=sqlite3.Row
        wake_version=wake_database.execute('PRAGMA data_version').fetchone()[0]
        with store.transaction(root) as db:
            instance = store.require(db, 'instances', ident)
            if is_terminal_instance(instance) or (instance.get('worker_recovery') or {}).get('blocked'):
                return
            if instance['state'] == 'failed':
                instance['state'] = 'idle'
            instance.pop('active_request', None)
            instance.update(worker_protocol=2, pid=os.getpid(), process_started=process_start_time())
            store.put(db, 'instances', ident, instance)
            for request in store.instance_requests(db, ident, states=('running',)):
                request.update(state='interrupted', recovery=True)
                request.pop('completed_at', None)
                request.pop('retry_at', None)
                store.put(db, 'requests', request['id'], request)
                store.emit(db, ident, 'request.interrupted', {'id': request['id'], 'reason': 'worker-restart'})

        boot_attempts = 0
        while True:
            with contextlib.closing(store.reader(root)) as db:
                instance = store.require(db, 'instances', ident)
            if is_terminal_instance(instance):
                return
            try:
                controller = json.loads((root / 'controller.json').read_text())
                config = controller['config']
                poll_seconds = float(config.get('poll_seconds', 0.1))
                max_retry_seconds = float(config.get('max_retry_seconds', 30.0))
                url = controller.get('url') or os.environ.get('COINTOS_SCHEDULER_URL')
                credential = os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN']
                process, server_url, env = launch(directory, instance, config, url, credential)
            except Exception as error:
                boot_attempts += 1
                poll_seconds = 0.1
                max_retry_seconds = 30.0
                try:
                    cfg = json.loads((root / 'controller.json').read_text()).get('config', {})
                    poll_seconds = float(cfg.get('poll_seconds', 0.1))
                    max_retry_seconds = float(cfg.get('max_retry_seconds', 30.0))
                except Exception:
                    pass
                delay = retry_delay(boot_attempts, poll_seconds, max_retry_seconds)
                with store.transaction(root) as db:
                    current = store.require(db, 'instances', ident)
                    if is_terminal_instance(current):
                        return
                    if current['state'] == 'failed':
                        current['state'] = 'idle'
                    current['last_error'] = str(error)
                    store.put(db, 'instances', ident, current)
                    blocked = worker_recovery.failed(db, current, config if 'config' in locals() else {}, component='native', delay=delay)
                    store.emit(db, ident, 'daemon.failed', {'error': str(error), 'retrying': not blocked, 'retry_in': delay})
                    if blocked:return
                    if inference_health.category(error) != 'inference_error':
                        for pending in store.instance_requests(db, ident, states=('queued', 'interrupted', 'failed')):
                            inference_health.failure(db, current, pending, error)
                            pending.update(state='failed', last_error=str(error))
                            store.put(db, 'requests', pending['id'], pending)
                            store.emit(db, ident, 'request.failed', {'id': pending['id'], 'reason': pending['inference_failure']})
                        current.update(state='failed', inference_blocked=True)
                        store.put(db, 'instances', ident, current)
                        return
                if not _sleep_paced(root, ident, delay, poll_seconds):
                    return
                continue

            relaunch = False
            mcp_stop=threading.Event()
            process_fd=-1
            with contextlib.suppress(OSError,AttributeError,TypeError):
                process_fd=os.pidfd_open(process.pid)
            try:
                password = (directory / 'password').read_text()
                with store.transaction(root) as db:
                    current = store.require(db, 'instances', ident)
                    if is_terminal_instance(current):
                        return
                    if current['state'] == 'failed':
                        current['state'] = 'idle'
                    current.pop('last_error', None)
                    current.update(server_url=server_url, server_pid=process.pid)
                    worker_recovery.started(db, current, config)
                    store.put(db, 'instances', ident, current)
                    store.emit(db, ident, 'daemon.ready', {'pid': os.getpid(), 'session': instance['session']})
                try:
                    _setup_native_session(root, ident, instance, server_url, password, config, env.get('COINTOS_OPENAI_LEASE_ID'))
                    station = instance['station']
                    servers = station.get('mcp', {})
                    cointos = servers.get('cointos', {})
                    required = ('cointos',) if (
                        cointos.get('command', [])[-2:] == ['-m', 'cointos.mcp']
                        and cointos.get('enabled') is not False and cointos.get('disabled') is not True
                    ) else ()
                    if servers:
                        try:
                            initialize_mcp(server_url, password, station, config.get('startup_seconds', 30),
                                           required=required)
                        except (OSError, ValueError, KeyError):
                            if required:
                                raise
                except Exception as error:
                    from . import discovery
                    if isinstance(error, discovery.CredentialAccountMismatch):
                        with store.transaction(root) as db:
                            current = store.require(db, 'instances', ident)
                            if is_terminal_instance(current):
                                return
                            current['last_error'] = str(error)
                            current['configuration_error'] = str(error)
                            store.put(db, 'instances', ident, current)
                            store.emit(db, ident, 'instance.configuration_error', {'error': str(error)})
                        if process.poll() is None:
                            processes.stop(process.pid, process=process)
                        return
                    boot_attempts += 1
                    delay = retry_delay(boot_attempts, poll_seconds, max_retry_seconds)
                    with store.transaction(root) as db:
                        current = store.require(db, 'instances', ident)
                        if is_terminal_instance(current):
                            return
                        current['last_error'] = str(error)
                        store.put(db, 'instances', ident, current)
                        blocked = worker_recovery.failed(db, current, config, component='native', delay=delay)
                        store.emit(db, ident, 'daemon.failed', {'error': str(error), 'retrying': not blocked, 'retry_in': delay})
                        if blocked:return
                    if process.poll() is None:
                        processes.stop(process.pid, process=process)
                    if not _sleep_paced(root, ident, delay, poll_seconds):
                        return
                    relaunch = True
                    continue

                boot_attempts = 0
                if instance['station'].get('mcp'):
                    threading.Thread(target=monitor_mcp,args=(process,server_url,password,instance['station'],mcp_stop,root,ident),daemon=True).start()

                # Health receipts are content-free; output retention remains gated
                # inside the observer by the diagnostics policy.
                threading.Thread(target=observe, args=(root, ident, server_url, password, instance['session']), daemon=True).start()

                while process.poll() is None:
                    if wake_fd >= 0:
                        with contextlib.suppress(BlockingIOError):
                            while os.read(wake_fd, 65536):
                                pass
                    now = time.time()
                    request = None
                    # Idle inspection reuses the read-only wake connection and reads
                    # only pending request rows via requests_admission_status.
                    if wake_database is not None:
                        idle_instance = store.require_instance_metadata(wake_database, ident)
                        idle_pending = store.pending_request_metadata(wake_database, ident)
                        idle_has_terminal = (
                            not idle_pending
                            and idle_instance.get('lifetime') == 'job'
                            and idle_instance.get('completion', 'turn') != 'explicit'
                            and store.has_terminal_requests(wake_database, ident)
                        )
                    else:
                        with contextlib.closing(store.reader(root)) as db:
                            idle_instance = store.require(db, 'instances', ident)
                            idle_pending = store.pending_request_metadata(db, ident)
                            idle_has_terminal = (
                                not idle_pending
                                and idle_instance.get('lifetime') == 'job'
                                and idle_instance.get('completion', 'turn') != 'explicit'
                                and store.has_terminal_requests(db, ident)
                            )
                    if idle_instance.get('compaction', True) != instance.get('compaction', True):
                        return
                    if is_terminal_instance(idle_instance):return
                    recoverable=[item for item in idle_pending if item['state'] in ('interrupted','failed')]
                    queued=any(item['state']=='queued' for item in idle_pending)
                    backend_info = (config.get('backends') or {}).get(idle_instance.get('backend')) or {}
                    local_agent = backend_info.get('location', idle_instance.get('backend_location')) == 'local'
                    admission_ready = (not local_agent) or idle_instance.get('local_admission') != 'benched'
                    due=admission_ready and ((bool(recoverable) and now>=recoverable[0].get('retry_at',0)) or (not recoverable and queued))
                    settles=(idle_instance.get('lifetime')=='job' and idle_instance.get('completion','turn')!='explicit'
                             and not idle_pending and idle_has_terminal)
                    if idle_instance['state']!='failed' and (idle_instance['state']=='paused' or
                            (not due and not settles and not idle_instance.get('active_request'))):
                        retry_wait = (max(0.0, recoverable[0].get('retry_at', 0) - now)
                                      if idle_instance['state'] != 'paused' and recoverable and now < recoverable[0].get('retry_at', 0) else None)
                        wait_timeout = (retry_wait if process_fd >= 0 else min(poll_seconds, retry_wait)) if retry_wait is not None else (None if process_fd >= 0 else poll_seconds)
                        if wake_fd>=0:wake_version=_wait_for_commit(wake_fd,wake_database,wake_version,wait_timeout,process_fd)
                        else:time.sleep(min(poll_seconds,.1) if retry_wait is None else min(poll_seconds,.1,retry_wait))
                        continue
                    with store.transaction(root) as db:
                        instance = store.require(db, 'instances', ident)
                        if is_terminal_instance(instance):
                            return
                        if instance['state'] == 'failed':
                            instance['state'] = 'idle'
                            store.put(db, 'instances', ident, instance)
                        pending_requests = store.instance_requests(db, ident, states=('interrupted', 'failed', 'queued'))
                        backend_info = (config.get('backends') or {}).get(instance.get('backend')) or {}
                        local_agent = backend_info.get('location', instance.get('backend_location')) == 'local'
                        admission_ready = (not local_agent) or instance.get('local_admission') != 'benched'
                        if instance['state'] != 'paused':
                            recoverable = [item for item in pending_requests if item['state'] in ('interrupted', 'failed')]
                            queued = [item for item in pending_requests if item['state'] == 'queued']
                            if not admission_ready:
                                # A benched local agent keeps its queued input; the
                                # scheduler activates it when a seat is available.
                                pass
                            elif recoverable:
                                candidate = recoverable[0]
                                if now >= candidate.get('retry_at', 0):
                                    request = candidate
                                    request['state'] = 'running'
                                    request['recovery'] = True
                                    request.pop('retry_at', None)
                                    request.pop('completed_at', None)
                                    instance['active_request'] = request['id']
                                    store.put(db, 'requests', request['id'], request)
                                    store.put(db, 'instances', ident, instance)
                                    store.emit(db, ident, 'request.running', {'id': request['id'], 'recovery': True})
                            elif queued:
                                request = queued[0]
                                request['state'] = 'running'
                                request.pop('retry_at', None)
                                request.pop('completed_at', None)
                                instance['active_request'] = request['id']
                                store.put(db, 'requests', request['id'], request)
                                store.put(db, 'instances', ident, instance)
                                store.emit(db, ident, 'request.running', {'id': request['id']})
                            else:
                                changed_inst = False
                                if instance.pop('active_request', None) is not None:
                                    changed_inst = True
                                if (instance.get('lifetime') == 'job' and instance.get('completion', 'turn') != 'explicit'
                                        and not store.pending_request_metadata(db, ident)
                                        and store.has_terminal_requests(db, ident)):
                                    instance['state'] = 'complete'
                                    store.put(db, 'instances', ident, instance)
                                    store.emit(db, ident, 'instance.complete', {})
                                    return
                                if changed_inst:
                                    store.put(db, 'instances', ident, instance)
                    if not request:
                        retry_wait = (max(0.0, recoverable[0].get('retry_at', 0) - time.time())
                                      if instance['state'] != 'paused' and recoverable and time.time() < recoverable[0].get('retry_at', 0) else None)
                        wait_timeout = (retry_wait if process_fd >= 0 else min(poll_seconds, retry_wait)) if retry_wait is not None else (None if process_fd >= 0 else poll_seconds)
                        if wake_fd >= 0:
                            wake_version=_wait_for_commit(wake_fd,wake_database,wake_version,wait_timeout,process_fd)
                        else:
                            time.sleep(min(poll_seconds, .1) if retry_wait is None else min(poll_seconds, .1, retry_wait))
                        continue

                    def output(value):
                        with store.transaction(root) as db:
                            if privacy.diagnostics(instance):
                                store.emit(db, ident, 'output', {'request': request['id'], 'output': value})

                    prepare_native_context(root / 'instances' / ident, request, config['backends'][instance['backend']])
                    seed_native_history(server_url, password, instance, request, config['backends'][instance['backend']], config=config)
                    active_injected = []
                    last_error = None
                    router_exhausted = False
                    stall_terminal = False
                    missing_after_resubmit = False
                    try:
                        need_wait = True
                        if request.get('recovery'):
                            current_history = history(server_url, password, instance['session'])
                            reconciled, tail = reconcile_native_request(current_history, request)
                            if reconciled == 'complete':
                                output({'type': 'session.result', 'session': instance['session'], 'messages': tail})
                                state = 'complete'
                                need_wait = False
                            elif reconciled == 'exhausted':
                                output({'type': 'session.result', 'session': instance['session'], 'messages': tail})
                                state = 'exhausted'
                                need_wait = False
                            elif reconciled == 'interrupted':
                                recover_with_input_admission(root, ident, server_url, password,
                                    instance['session'], active_injected, process, poll_seconds, wake_fd, wake_database)
                            else:
                                native(server_url, password, 'session/' + instance['session'] + '/prompt', {
                                    'id': request_message_id(request['id']), 'text': request['text'], 'resume': True},
                                    timeout=DEFAULT_CONTROL_TIMEOUT)
                        else:
                            native(server_url, password, 'session/' + instance['session'] + '/prompt', {
                                'id': request_message_id(request['id']), 'text': request['text'], 'resume': True},
                                timeout=DEFAULT_CONTROL_TIMEOUT)

                        record_native_admission(root,ident,request['id'])

                        if need_wait:
                            # The waiter runs separately so inbox admission remains independent of inference/tools.
                            completed = []
                            done_r, done_w = os.pipe()
                            os.set_blocking(done_r, False)
                            def _start_waiter():
                                def wait():
                                    try:
                                        completed.append(native(server_url, password, 'experimental/session/' + instance['session'] + '/wait', {}))
                                    except Exception as error:
                                        completed.append(error)
                                    finally:
                                        with contextlib.suppress(OSError):
                                            os.write(done_w, b'1')
                                t = threading.Thread(target=wait, daemon=True)
                                t.start()
                                return t
                            waiter = _start_waiter()
                            waited_injections = 0
                            next_form_check = 0
                            next_progress_check = 0
                            stall_seconds = config.get("inference_stall_seconds", 300)
                            abort_seconds = config.get("inference_stall_abort_seconds", max(float(stall_seconds) * 2, 600))
                            max_stall_recoveries = int(config.get("inference_stall_max_recoveries", 2))
                            watchdog = inference_health.ProgressWatchdog(stall_seconds, abort_seconds=abort_seconds)
                            tool_since = next((
                                float(value) for value in (
                                    request.get('created_at'), request.get('admitted_at'),
                                    instance.get('created_at'))
                                if isinstance(value, (int, float)) and not isinstance(value, bool)
                            ), None)
                            if tool_since is not None:
                                tool_since -= 5.0
                            stalled_abort = False
                            stall_terminal = False
                            try:
                                while process.poll() is None:
                                    admit_and_inject(root, ident, server_url, password, instance['session'], active_injected)
                                    while waiter.is_alive() and process.poll() is None:
                                        now_mono = time.monotonic()
                                        if now_mono>=next_form_check:
                                            next_form_check=now_mono+1
                                            with contextlib.suppress(OSError,ValueError,KeyError):
                                                cancel_unattended_forms(server_url,password,instance['session'])
                                        if now_mono >= next_progress_check:
                                            next_progress_check = now_mono + 15
                                            with contextlib.closing(store.reader(root)) as db:
                                                live = store.require(db, 'instances', ident)
                                                streamed = inference_health.stream_progress(db, live, request)
                                                declared_tool = inference_health.declared_tool_running(
                                                    db, ident, since=tool_since, until=time.time())
                                            waiting = live.get('awaiting_event') or live['state'] == 'paused'
                                            try:
                                                sched_token = (root / 'token').read_text().strip()
                                            except OSError:
                                                sched_token = None
                                            prefilled = inference_health.native_prefill_progress(url, sched_token, ident)
                                            try:
                                                progress = history(server_url, password, instance['session'])
                                                signature = store.digest(progress)
                                            except Exception:
                                                signature = watchdog.signature
                                            reported = watchdog.observe(signature, progress=(streamed, prefilled), waiting=waiting)
                                            if declared_tool:
                                                # A tool call inside its caller-declared timeout is
                                                # bounded active work, not a silent wedge. Keep the
                                                # silence clock from firing or aborting until it ends
                                                # or exceeds that declared bound.
                                                watchdog.hold()
                                                reported = False
                                            if reported:
                                                try:
                                                    sched_token = (root / 'token').read_text().strip()
                                                except OSError:
                                                    sched_token = None
                                                queued_local = inference_health.queued_behind_local_job(url, sched_token, ident)
                                                with store.transaction(root) as db:
                                                    store.emit(db, ident, 'inference.stalled', {
                                                        'id': request['id'], 'backend': instance['backend'],
                                                        'reason': 'no_native_progress', 'seconds': watchdog.seconds,
                                                        'classification': 'queued_behind_local_job' if queued_local else 'native_wedge'})
                                            if not waiting and watchdog.abort_seconds is not None and not watchdog.aborted:
                                                try:
                                                    sched_token = (root / 'token').read_text().strip()
                                                except OSError:
                                                    sched_token = None
                                                queued_local = inference_health.queued_behind_local_job(url, sched_token, ident)
                                                if queued_local:
                                                    # Legitimate local GPU queue wait: never abort or kill healthy work.
                                                    watchdog.changed_at = time.monotonic()
                                                elif declared_tool:
                                                    watchdog.hold()
                                                elif watchdog.should_abort(waiting=waiting):
                                                    with store.transaction(root) as db:
                                                        store.emit(db, ident, 'inference.stall_abort', {
                                                            'id': request['id'], 'backend': instance['backend'],
                                                            'reason': 'no_native_progress', 'seconds': watchdog.abort_seconds,
                                                            'classification': 'native_wedge'})
                                                    _abort_stalled_native(server_url, password, instance['session'], waiter, process)
                                                    stalled_abort = True
                                                    break
                                        if wake_fd >= 0:
                                            now_mono = time.monotonic()
                                            wait_for = max(0.01, min(next_form_check - now_mono, next_progress_check - now_mono))
                                            fds = [done_r, wake_fd] + ([process_fd] if process_fd >= 0 else [])
                                            ready = select.select(fds, [], [], wait_for)[0]
                                            if done_r in ready:
                                                with contextlib.suppress(BlockingIOError):
                                                    while os.read(done_r, 1024):
                                                        pass
                                            if wake_fd in ready:
                                                with contextlib.suppress(BlockingIOError):
                                                    while os.read(wake_fd, 65536):
                                                        pass
                                                current_ver = wake_database.execute('PRAGMA data_version').fetchone()[0]
                                                if current_ver != wake_version:
                                                    wake_version = current_ver
                                                    admit_and_inject(root, ident, server_url, password, instance['session'], active_injected)
                                        else:
                                            admit_and_inject(root, ident, server_url, password, instance['session'], active_injected)
                                            waiter.join(poll_seconds)
                                    if stalled_abort:
                                        break
                                    admit_and_inject(root, ident, server_url, password, instance['session'], active_injected)
                                    if len(active_injected) > waited_injections:
                                        waited_injections = len(active_injected)
                                        completed.clear()
                                        with contextlib.suppress(BlockingIOError):
                                            while os.read(done_r, 1024):
                                                pass
                                        waiter = _start_waiter()
                                        continue
                                    break
                            finally:
                                with contextlib.suppress(OSError):
                                    os.close(done_r)
                                with contextlib.suppress(OSError):
                                    os.close(done_w)
                            if stalled_abort:
                                stall_terminal, last_error = _record_stall_abort(
                                    root, ident, request['id'], watchdog.abort_seconds, max_stall_recoveries)
                                state = 'interrupted'
                                if process.poll() is not None and not stall_terminal:
                                    relaunch = True
                            else:
                                if not completed or isinstance(completed[0], Exception):
                                    cause = completed[0] if completed and isinstance(completed[0], Exception) else 'native execution wait interrupted'
                                    raise RuntimeError(str(cause))
                                final = history(server_url, password, instance['session'])
                                last_user = max((i for i, item in enumerate(final) if item.get('type') == 'user'), default=-1)
                                output({'type': 'session.result', 'session': instance['session'], 'messages': final[last_user + 1:]})

                                scoped, _ = reconcile_native_request(final, request)
                                injected_outcomes = {key: reconcile_native_request(final, {'id': key})[0] for key in active_injected}
                                if scoped == 'exhausted' or 'exhausted' in injected_outcomes.values() or is_terminal_context_exhausted(final[last_user + 1:]):
                                    state = 'exhausted'
                                elif scoped == 'missing' and request.get('native_inbox') == 'enqueued':
                                    state = 'interrupted'
                                    missing_after_resubmit = True
                                    last_error = 'steered input missing from native history after resubmission'
                                elif scoped == 'interrupted' or interrupted(final):
                                    state = 'interrupted'
                                    last_error = str(native_turn_error(final[last_user + 1:]) or 'turn interrupted before completion')
                                else:
                                    state = 'complete'
                    except Exception as error:
                        state = 'exhausted' if model.is_context_error(str(error)) else 'interrupted'
                        last_error = type(error).__name__ + ': ' + str(error)
                        output({'type': 'error', 'message': last_error})

                    with contextlib.closing(store.reader(root)) as db:
                        if store.require(db, 'instances', ident)['state'] == 'complete':
                            return
                        failed_request = store.require(db, 'requests', request['id'])
                    backend = config['backends'][instance['backend']]
                    credential_refused = (state == 'interrupted' and backend.get('mode') == 'opencode'
                        and backend.get('provider') == 'openai' and backend.get('source_db')
                        and (failed_request.get('inference_failure') == 'access_refused'
                             or inference_health.category(last_error) == 'access_refused'))
                    if credential_refused:
                        rejected_access = getattr(getattr(process, 'lease_server', None), 'last_issued', None)
                        if retry_native_credentials(root, ident, request['id'], config, rejected_access):
                            relaunch = True
                            break
                    if state in ('interrupted', 'exhausted') and 'backend_fallbacks' in instance:
                        try:
                            failed_history = history(server_url, password, instance['session'])
                            if unusable_first_response(failed_history, request):
                                from .service import first_response_fallback
                                if first_response_fallback(root, ident, config, request['id'], last_error or 'unusable first response'):
                                    relaunch = True
                                    break
                                router_exhausted = True
                        except (OSError, ValueError, KeyError):
                            pass  # No verified boundary means ordinary retained recovery.
                    if state == 'exhausted':
                        transcript = persist_transcript(root, ident, server_url, password, instance['session']) if privacy.diagnostics(instance) else {'native_session': instance['session']}
                        with store.transaction(root) as db:
                            native_events.exhaust(db, ident, request['id'], transcript_available=transcript is not None)
                        return
                    elif state == 'interrupted':
                        with store.transaction(root) as db:
                            current = store.require(db, 'requests', request['id'])
                            interrupted_reason = current.get('inference_failure')
                            if current['state'] != 'cancelled':
                                attempts = int(current.get('attempts', 0)) + 1
                                delay = retry_delay_with_provider(attempts, poll_seconds, max_retry_seconds,
                                                                  last_error or current.get('last_error'))
                                if current.get('inference_failure') in ('access_refused', 'model_unavailable', 'invalid_request'):
                                    last_error = current.get('last_error') or last_error
                                terminal_failure = inference_health.failure(db, instance, current, last_error or 'turn interrupted',
                                    retrying=False if (router_exhausted or stall_terminal or missing_after_resubmit) else None)
                                # Report a deliberate cancellation as such, never as the
                                # stale backend failure that preceded it.
                                if inference_health.category(last_error or 'turn interrupted') == 'interrupted':
                                    interrupted_reason = 'interrupted'
                                current.update(state='failed' if terminal_failure else 'interrupted', recovery=True, attempts=attempts,
                                               last_error=last_error or 'turn interrupted',
                                               retry_at=time.time() + delay)
                                current.pop('completed_at', None)
                                store.put(db, 'requests', request['id'], current)
                                store.emit(db, ident, 'request.failed' if terminal_failure else 'request.interrupted', {
                                    'id': request['id'], 'error': current['last_error'],
                                    'backend': instance['backend'],
                                    'reason': interrupted_reason,
                                    'attempts': attempts,
                                    'retrying': not terminal_failure, 'retry_in': delay
                                })
                            else:
                                delay = poll_seconds
                                store.emit(db, ident, 'request.cancelled', {'id': request['id']})
                            for inj_id in active_injected:
                                inj_req = store.get(db, 'requests', inj_id)
                                if inj_req and inj_req['state'] != 'cancelled':
                                    inj_attempts = int(inj_req.get('attempts', 0)) + 1
                                    inj_req.update(state='failed' if current.get('state') == 'failed' else 'interrupted', recovery=True, attempts=inj_attempts,
                                                   last_error=last_error or 'turn interrupted',
                                                   retry_at=time.time() + delay)
                                    inj_req.pop('completed_at', None)
                                    store.put(db, 'requests', inj_id, inj_req)
                                    store.emit(db, ident, 'request.failed' if inj_req['state'] == 'failed' else 'request.interrupted', {
                                        'id': inj_id, 'error': inj_req['last_error'],
                                        'backend': instance['backend'], 'reason': interrupted_reason,
                                        'attempts': inj_attempts,
                                        'retrying': inj_req['state'] != 'failed', 'retry_in': delay
                                    })
                            inst = store.require(db, 'instances', ident)
                            inst.pop('active_request', None)
                            if current.get('state') == 'failed':
                                inst.update(inference_blocked=True, last_error=current['last_error'])
                                if inst['state'] not in ('paused', 'stopped', 'deleted'):inst['state']='failed'
                            store.put(db, 'instances', ident, inst)
                    else:
                        with store.transaction(root) as db:
                            current = store.require(db, 'requests', request['id'])
                            if current['state'] != 'cancelled':
                                inference_health.success(db, instance)
                                current.pop('native_inbox', None)
                                current.update(state='complete', completed_at=time.time())
                                for transient in ('recovery', 'retry_at', 'last_error', 'attempts', 'inference_failure'):
                                    current.pop(transient, None)
                                store.put(db, 'requests', request['id'], current)
                            store.emit(db, ident, 'request.' + current['state'], {'id': request['id']})
                            for inj_id in active_injected:
                                inj_req = store.get(db, 'requests', inj_id)
                                if inj_req and inj_req['state'] != 'cancelled':
                                    # A steer acknowledgement can precede native inbox drain.
                                    # Reconcile the same message ID before resubmitting it.
                                    if injected_outcomes[inj_id] == 'missing' and inj_req.get('native_inbox') != 'delivered':
                                        inj_req.update(state='interrupted', recovery=True,
                                                       last_error='steered input missing from native history')
                                        store.put(db, 'requests', inj_id, inj_req)
                                        store.emit(db, ident, 'request.interrupted', {
                                            'id': inj_id, 'error': inj_req['last_error'], 'retrying': True, 'retry_in': 0})
                                        continue
                                    inj_req.update(state='complete', completed_at=time.time())
                                    for transient in ('recovery', 'retry_at', 'last_error', 'attempts', 'inference_failure', 'native_inbox'):
                                        inj_req.pop(transient, None)
                                    store.put(db, 'requests', inj_id, inj_req)
                                    store.emit(db, ident, 'request.' + inj_req['state'], {'id': inj_id})
                            # Clear backoff on any sibling interrupted requests so they reconcile immediately.
                            for sibling in store.instance_requests(db, ident, states=('interrupted', 'failed')):
                                if 'retry_at' in sibling:
                                    sibling.pop('retry_at', None)
                                    store.put(db, 'requests', sibling['id'], sibling)
                            inst = store.require(db, 'instances', ident)
                            inst.pop('active_request', None)
                            if inst.get('lifetime') == 'job' and inst.get('completion', 'turn') != 'explicit' and inst['state'] not in ('stopped', 'deleted') and not store.instance_requests(
                                db, ident, states=('queued', 'running', 'interrupted', 'failed')
                            ):
                                inst['state'] = 'complete'
                                store.emit(db, ident, 'instance.complete', {})
                            store.put(db, 'instances', ident, inst)
                        privacy.scrub_completed(root, ident)
                        if privacy.policy(instance.get('privacy'))['completed_turns'] == 'discard':
                            with contextlib.closing(store.reader(root)) as db:
                                pending = bool(store.instance_requests(db, ident, states=('queued', 'running', 'interrupted', 'failed')))
                            if not pending:
                                try:
                                    native(server_url, password, 'session/' + instance['session'], method='DELETE')
                                    privacy.compact_native(directory)
                                    new_session = 'ses_' + secrets.token_hex(16)
                                    native(server_url, password, 'session', {'id': new_session, 'title': instance.get('title', ident), 'directory': instance['station']['directory']})
                                    native(server_url, password, 'session/' + new_session + '/model', {'model': session_model(config, instance)})
                                    with store.transaction(root) as db:
                                        inst = store.require(db, 'instances', ident)
                                        inst['session'] = new_session
                                        store.put(db, 'instances', ident, inst)
                                        store.emit(db, ident, 'session.rotated', {'privacy': 'completed-turn-discarded'})
                                except Exception as error:
                                    with store.transaction(root) as db:
                                        store.emit(db, ident, 'daemon.failed', {'error': 'session rotation failed: ' + str(error), 'retrying': True})
                                    relaunch = True
                                    break

                rc = process.poll()
                if not relaunch and rc is not None and rc != 0:
                    boot_attempts += 1
                    delay = retry_delay(boot_attempts, poll_seconds, max_retry_seconds)
                    with store.transaction(root) as db:
                        current = store.require(db, 'instances', ident)
                        current.pop('active_request', None)
                        if not is_terminal_instance(current):
                            current['last_error'] = f'private OpenCode server exited with status {rc}'
                            store.put(db, 'instances', ident, current)
                            blocked = worker_recovery.failed(db, current, config, component='native', delay=delay)
                            store.emit(db, ident, 'daemon.failed', {
                                'error': current['last_error'], 'retrying': not blocked, 'retry_in': delay
                            })
                            if blocked:return
                            relaunch = True
            finally:
                mcp_stop.set()
                if process_fd>=0:os.close(process_fd)
                if process.poll() is None:
                    processes.stop(process.pid,process=process)
                _reconcile_credentials(root, ident)

            if not relaunch:
                return
            if not _sleep_paced(root, ident, retry_delay(boot_attempts, poll_seconds, max_retry_seconds), poll_seconds):
                return
    finally:
        if wake_fd >= 0:
            os.close(wake_fd)
        if wake_database is not None:wake_database.close()
        owner.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--id', required=True)
    args = parser.parse_args()
    work(args.root, args.id)


if __name__ == '__main__':
    main()
