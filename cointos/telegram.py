"""Telegram source/sink/tool adapter; credentials remain controller-owned."""
import os
import contextlib
import urllib.request
import shutil
import tempfile
from pathlib import Path
from . import telegram_api as api


def credentials(config):
    if config.get('env_file'):
        values = {}
        for line in Path(config['env_file']).expanduser().read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key, value = line.split('=', 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
        token = values.get(config.get('token_env', 'AGENT_TELEGRAM_BOT_TOKEN'))
    else:
        token = os.environ.get(config.get('token_env', 'AGENT_TELEGRAM_BOT_TOKEN'))
    if not token:
        raise ValueError('Telegram credential unavailable')
    return token


def bind(config, station):
    """Intersect provider policy with declared file grants, independently of cwd."""
    if not config.get('file_root'):
        return {**config, 'file_root':None, 'file_read_roots':[], 'file_write_roots':[]}
    ceiling=Path(config['file_root']).expanduser().resolve()
    roots=station.get('filesystem_roots',[str(ceiling)])
    def intersection(paths):
        result=[]
        for value in paths:
            path=Path(value).expanduser().resolve()
            if path.is_relative_to(ceiling):result.append(str(path))
            elif ceiling.is_relative_to(path):result.append(str(ceiling))
        return list(dict.fromkeys(result))
    reads=intersection([*roots,*station.get('read_paths',[]),*station.get('knowledge_read',[])])
    writes=intersection([*roots,*station.get('knowledge_write',[])])
    forbidden=list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in station.get('forbidden_roots',[])))
    return {**config,'file_root':str(ceiling) if reads or writes else None,
            'file_read_roots':reads,'file_write_roots':writes,'file_forbidden_roots':forbidden}


def _file_roots(config, access):
    # Unbound adapter calls retain their explicit provider root; actor calls use
    # the read/write intersections computed by bind, including an empty grant.
    return config.get('file_'+access+'_roots', [config['file_root']] if config.get('file_root') else [])


def catalog(config):
    declarations = [api.DISCOVERY, *([api.DOWNLOAD] if _file_roots(config,'write') else []), *[api.declaration(name) for name in api.METHODS]]
    return [{'name': item['function']['name'], 'description': item['function']['description'],
        'inputSchema': item['function']['parameters']} for item in declarations]


def call(config, name, arguments):
    if name == 'telegram_tools':
        result, _ = api.discover(arguments)
        result['next'] = 'Call the selected tools through this MCP server.'
        return result
    if name == 'telegram_download_file':
        roots=_file_roots(config,'write')
        if not roots:raise ValueError('Telegram download has no local file grant')
        supplied=Path(arguments['destination']).expanduser()
        if not supplied.is_absolute():raise ValueError('Telegram download needs an absolute destination')
        destination=supplied.resolve()
        if any(destination.is_relative_to(Path(denied)) for denied in config.get('file_forbidden_roots', [])):
            raise ValueError('download destination is inside a protected root')
        if not any(destination.is_relative_to(Path(root)) for root in roots) or destination.exists():
            raise ValueError('download destination must be new and inside the granted file root')
        token = credentials(config)
        result = api.request(token, 'getFile', {'file_id': arguments['file_id']}, config.get('timeout', 30))
        if not result.get('ok'):
            return result
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=destination.parent)
        fd_owned = True
        try:
            with urllib.request.urlopen('https://api.telegram.org/file/bot' + token + '/' + result['result']['file_path'], timeout=config.get('timeout', 30)) as source:
                fd_owned = False
                with os.fdopen(fd, 'wb') as target:
                    shutil.copyfileobj(source, target)
                    target.flush(); os.fsync(target.fileno())
            os.link(temporary, destination)
        except Exception:
            if fd_owned:
                with contextlib.suppress(OSError): os.close(fd)
            return {'ok': False, 'error': 'Telegram file download failed; existing files preserved'}
        finally:
            Path(temporary).unlink(missing_ok=True)
        return {'ok': True, 'path': str(destination), 'bytes': destination.stat().st_size}
    def check_files(value):
        if isinstance(value, dict):
            if set(value) == {'path'}:
                supplied=Path(value['path']).expanduser()
                if not supplied.is_absolute():raise ValueError('Telegram upload needs an absolute file path')
                path=supplied.resolve()
                if any(path.is_relative_to(Path(denied)) for denied in config.get('file_forbidden_roots', [])):
                    raise ValueError("Telegram upload is inside a protected root")
                if not any(path.is_relative_to(Path(root).expanduser().resolve()) for root in _file_roots(config,'read')):
                    raise ValueError("Telegram upload is outside this execution's file grant")
                return {'path':str(path)}
            return {key:check_files(item) for key,item in value.items()}
        if isinstance(value,list):return [check_files(item) for item in value]
        return value
    arguments=check_files(arguments)
    method, parameters = api.prepare(name, arguments, config['user_id'], config['chat_id'])
    return api.request(credentials(config), method, parameters, config.get('timeout', 30))


def plan(config, event):
    payload = event['payload']
    if config.get('acknowledge_source'):
        message = payload.get('message', {})
        sender = message.get('from') or {}
        message_id = message.get('message_id')
        if (event['type'] != 'telegram.message'
                or event['publisher'] != 'source:' + config['acknowledge_source']
                or payload.get('route') != 'bound'
                or message.get('chat', {}).get('id') != config['chat_id']
                or sender.get('id') != config['user_id']
                or sender.get('is_bot')
                or type(message_id) is not int or message_id <= 0):
            return []
        return [{'method': 'setMessageReaction', 'parameters': {
            'chat_id': config['chat_id'], 'message_id': message_id,
            'reaction': [{'type': 'emoji', 'emoji': '👍'}],
        }}]
    text = payload['text']
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Telegram text delivery needs nonempty text')
    bot_owner = config.get('bot') or config.get('identity')
    publisher = event.get('publisher')
    sender_label = payload.get('from_name')
    if not sender_label and publisher and bot_owner and publisher != bot_owner:
        sender_label = publisher
    if isinstance(sender_label, str) and sender_label.strip():
        prefix = f'[{sender_label.strip()}]'
        if not text.lstrip().startswith(prefix):
            text = f'{prefix} {text}'
    return [{'method': 'sendMessage', 'parameters': {'chat_id': config['chat_id'], 'text': text[index:index+4000]}}
        for index in range(0, len(text), 4000)]


def execute(config, operation):
    return api.request(credentials(config), operation['method'], operation['parameters'], config.get('timeout', 30))


def events(config, name, arguments, result):
    method = name.removeprefix('telegram_')
    if result.get('ok') and api.is_delivery(method) and config.get('receipt_stream'):
        return [{'type': 'telegram.message.delivered', 'payload': {'method': method,
            'arguments': arguments, 'receipt': result, 'text': arguments.get('text', arguments.get('caption', method))}}]
    return []
