"""Standalone private local OpenCode launcher using an external inference binding."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import uuid

from cointos_scheduler.client import call
from . import processes

DEFAULT_URL = 'http://127.0.0.1:4210'
TMPFS_DIR = Path('/dev/shm')
BINARY = Path.home() / '.opencode/bin/opencode'
DENIED = ('--server', '--session', '-s', '--continue', '-c', '--attach',
          '--resume', '--model', '-m')
PLUGIN = """export default {
  id: \"cointos-scheduler-private\",
  async setup(ctx) {
    await ctx.model.transform(editor => {
      for (const model of editor.list()) {
        if (model.providerID !== \"runtime-local\") editor.remove(model.providerID, model.id);
      }
    });
    await ctx.session.hook(\"title\", event => { event.result = \"Private local session\"; });
  },
};
"""


def _user_config_dir() -> Path:
    base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    native = base / 'opencode2/opencode'
    legacy = base / 'opencode'
    return native if native.is_dir() else legacy


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def configured_settings() -> dict:
    return _read_json(_user_config_dir() / 'opencode.json')


def configured_cli() -> dict:
    return _read_json(_user_config_dir() / 'cli.json')


def private_mcp(directory: Path, settings: dict) -> dict:
    mcp = json.loads(json.dumps(settings.get('mcp', {})))
    for name, server in mcp.get('servers', {}).items():
        if name != 'playwright' or not isinstance(server, dict):
            continue
        command = list(server.get('command', []))
        if '--user-data-dir' in command:
            command[command.index('--user-data-dir') + 1] = str(directory / 'browser-profile')
        else:
            command += ['--user-data-dir', str(directory / 'browser-profile')]
        command += ['--output-dir', str(directory / 'browser-output')]
        server['command'] = ['env','PLAYWRIGHT_BROWSERS_PATH='+os.environ.get('PLAYWRIGHT_BROWSERS_PATH',str(Path.home()/'.cache/ms-playwright')),*command]
    return mcp


def environment(directory: Path, url: str, token: str, instance_id: str,
                workdir: Path | None = None, *, context=131072, output=32768) -> dict:
    for name in ('data', 'config', 'state', 'cache', 'tmp'):
        (directory / name).mkdir(mode=0o700, exist_ok=True)
    log = directory / 'data/opencode/log'
    log.mkdir(parents=True, mode=0o700, exist_ok=True)
    sink = log / 'opencode.log'
    if not sink.is_symlink():
        sink.symlink_to('/dev/null')
    settings = configured_settings()
    station = (workdir or Path.cwd()).resolve()
    plugin_dir = directory / 'plugin'
    plugin_dir.mkdir(mode=0o700)
    (plugin_dir / 'index.mjs').write_text(PLUGIN)
    (plugin_dir / 'package.json').write_text('{"type":"module"}')
    config = {
        **settings,
        'model': 'runtime-local/default',
        'small_model': 'runtime-local/default',
        'providers': {'runtime-local': {
            'package': '@opencode/ai/providers/openai-compatible',
            'settings': {'baseURL': url.rstrip('/') + '/v1', 'apiKey': token, 'timeout': False, 'headerTimeout':False, 'chunkTimeout':False},
            'models': {'default': {'name': 'Private local session',
                                   'limit': {'context': context, 'output': output}}},
        }},
        'plugins': [*settings.get('plugins', settings.get('plugin', [])), str(plugin_dir)],
        'mcp': private_mcp(directory, settings),
        'share': 'disabled', 'update': 'disable', 'snapshots': False,
        'instructions': [*settings.get('instructions', []),
                         *[str(p / 'AGENTS.md') for p in (*reversed(station.parents), station)]],
    }
    config.pop('plugin', None)
    path = directory / 'opencode.json'
    path.write_text(json.dumps(config))
    path.chmod(0o600)
    cli_path = directory / 'config/opencode/cli.json'
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(json.dumps(configured_cli()))
    cli_path.chmod(0o600)
    (directory / 'models.json').write_text('{}')
    env = {**os.environ,
           'XDG_DATA_HOME': str(directory / 'data'),
           'XDG_CONFIG_HOME': str(directory / 'config'),
           'XDG_STATE_HOME': str(directory / 'state'),
           'XDG_CACHE_HOME': str(directory / 'cache'),
           'TMPDIR': str(directory / 'tmp'),
           'OPENCODE_DB': ':memory:',
           'OPENCODE_CONFIG': str(path),
           'OPENCODE_MODELS_PATH': str(directory / 'models.json'),
           'OPENCODE_DISABLE_MODELS_FETCH': '1',
           'OPENCODE_DISABLE_FREE_MODELS':'1',
           'KT_HOOK_STATE_DIR':str(directory/'state/knowledgetrees'),
           'OPENCODE_CLI_CONFIG_CONTENT':json.dumps(configured_cli()),
           'OPENCODE_DISABLE_AUTOUPDATE': '1',
           'PRIVATE_BINDING_ID': instance_id}
    env.pop('OPENCODE_CONFIG_CONTENT', None)
    return env


def _choose_backend(url, token, requested):
    backends=call(url,token,'backends')
    local={key:value for key,value in backends.items() if value.get('location')=='local'}
    selected=requested or ('local' if 'local' in local else next(iter(sorted(local)),None))
    if selected not in local:raise SystemExit('Select a configured local backend.')
    return selected,local[selected]


def _cleanup(fd: int, pgid: int, directory: str, url: str, root: str, binding: str) -> int:
    path = Path(directory)
    if path.parent != TMPFS_DIR or not path.name.startswith('cointos-private-'):
        return 1
    try:
        with os.fdopen(fd, 'rb') as pipe:
            finished = pipe.read()
        if finished != b'done':
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            call(url, (Path(root)/'token').read_text().strip(), 'instances/' + binding + '/delete', {})
        except (ValueError,OSError) as error:
            print('Private binding cleanup will be reconciled by runtime: '+type(error).__name__,file=sys.stderr)
        shutil.rmtree(path, ignore_errors=True)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == '--cleanup':
        return _cleanup(int(args[1]), int(args[2]), args[3], args[4], args[5], args[6])
    parser=argparse.ArgumentParser(prog='cointos-private',description='Private local OpenCode with an in-memory database and tmpfs-only ancillary stores.')
    parser.add_argument('--url',default=os.environ.get('COINTOS_SCHEDULER_URL',DEFAULT_URL))
    parser.add_argument('--root',type=Path,default=Path.home()/'.local/state/cointos-scheduler')
    parser.add_argument('--backend')
    options,native=parser.parse_known_args(args)
    if (native and native[0] in ('attach','serve','service')) or any(a in DENIED or a.split('=',1)[0] in DENIED for a in native):
        raise SystemExit('Private sessions cannot attach, resume or select another model.')
    if not BINARY.is_file():raise SystemExit('Install the standard OpenCode executable first.')
    url=options.url;root=options.root.expanduser()
    token=(root/'token').read_text().strip()
    chosen,shape=_choose_backend(url,token,options.backend)
    binding_id='private-'+uuid.uuid4().hex
    client_key=hmac.new(token.encode(),binding_id.encode(),hashlib.sha256).hexdigest()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with tempfile.TemporaryDirectory(prefix='cointos-private-', dir=str(TMPFS_DIR)) as temp:
        directory = Path(temp)
        directory.chmod(stat.S_IRWXU)
        env = environment(directory, url, client_key, binding_id,context=shape.get('context',131072),output=shape.get('output',32768))
        call(url,token,'instances',{'id':binding_id,'backend':chosen,'driver':'external',
            'privacy':{'diagnostics':False},'station':{'directory':temp,'tools':[],'allowed_providers':['local']},
            'client_pid':os.getpid(),'client_started':Path('/proc/self/stat').read_text().split(') ',1)[1].split()[19],
            'client_boot':Path('/proc/sys/kernel/random/boot_id').read_text().strip()})
        command = [str(BINARY)]
        if native and native[0] == 'run':
            command += ['run', '--standalone', '--log-level', 'none', *native[1:]]
        else:
            command += ['--standalone', '--log-level', 'none', *native]
        # Install forwarding before the session starts: a signal that arrives before the
        # process exists is held and forwarded once it does, never handled by default.
        previous = {}
        shutdown = None
        state = {'process': None, 'pending': []}
        def stop(signum, _frame):
            nonlocal shutdown
            process = state['process']
            if process is None:
                state['pending'].append(signum)
                return
            if signum in (signal.SIGTERM,signal.SIGHUP):
                if shutdown is None:
                    shutdown=threading.Thread(target=processes.stop,args=(process.pid,),kwargs={'process':process,'group':True},daemon=True)
                    shutdown.start()
                return
            try:
                os.killpg(process.pid, signum)
            except ProcessLookupError:
                pass
        def restore():
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGWINCH):
            previous[signum] = signal.signal(signum, stop)
        try:process = subprocess.Popen(command, env=env, start_new_session=True)
        except BaseException:
            restore()
            call(url,token,'instances/'+binding_id+'/delete',{})
            raise
        read_fd, cleanup_fd = os.pipe()
        try:
            janitor = subprocess.Popen(
                [sys.executable, '-P', '-m', 'cointos_scheduler.private_session', '--cleanup',
                 str(read_fd), str(process.pid), temp, url, str(root), binding_id],
                pass_fds=(read_fd,), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except BaseException:
            restore()
            processes.stop(process.pid,process=process,group=True)
            os.close(cleanup_fd)
            call(url,token,'instances/'+binding_id+'/delete',{})
            raise
        finally:
            os.close(read_fd)
        state['process'] = process
        for signum in state['pending']:
            stop(signum, None)
        try:
            return process.wait()
        finally:
            if shutdown is not None:shutdown.join()
            else:processes.stop(process.pid,process=process,group=True)
            os.write(cleanup_fd, b'done')
            os.close(cleanup_fd)
            janitor.wait()
            restore()


if __name__ == '__main__':
    raise SystemExit(main())
