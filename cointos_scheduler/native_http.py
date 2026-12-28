"""HTTP transport for the native bounded-token control protocol."""
import base64
import http.client
import json
import threading
import time
import urllib.parse
import urllib.request
import urllib.error

from . import throughput

_ORIG_URLOPEN = urllib.request.urlopen
_POOL = threading.local()


class CacheLost(RuntimeError):
    pass


def _pooled_connection(scheme, host, port, timeout):
    conns = getattr(_POOL, 'conns', None)
    if conns is None:
        conns = {}
        _POOL.conns = conns
    key = (scheme, host, port)
    conn = conns.get(key)
    reused = conn is not None and conn.sock is not None
    if not reused:
        cls = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
        conn = cls(host, port, timeout=timeout)
        conns[key] = conn
    else:
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
    return key, conn, reused


def _drop_connection(key):
    conns = getattr(_POOL, 'conns', None)
    if conns is not None:
        conn = conns.pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _parse_response(response, body, on_frame):
    if response.headers.get_content_type() == 'application/x-ndjson':
        streamed = []
        streamed_prefill = 0
        while True:
            line = response.readline()
            if not line:
                raise RuntimeError('native stream ended without its terminal receipt')
            event = json.loads(line)
            if 'stream' not in event:
                break
            frame = event['stream']
            if 'prefill_tokens' in frame or 'prefill_reading' in frame:
                throughput.phase('prefill')
                ptok = frame.get('prefill_tokens')
                psec = frame.get('prefill_seconds')
                if type(ptok) is int and ptok > 0:
                    streamed_prefill += ptok
                    throughput.observe_prefill(
                        ptok,
                        seconds=psec if isinstance(psec, (int, float)) and not isinstance(psec, bool) and psec > 0 else None,
                        position=frame.get('position'),
                        total=frame.get('total'),
                    )
                elif 'prefill_reading' in frame:
                    throughput.observe_prefill_sample(frame['prefill_reading'])
                continue
            tokens = frame.get('tokens')
            if not isinstance(tokens, list) or not tokens or any(type(t) is not int for t in tokens):
                raise RuntimeError('invalid native token frame')
            piece_bytes = base64.b64decode(frame['pieces'], validate=True)
            streamed.extend(tokens)
            throughput.observe(len(tokens))
            if on_frame is not None:
                on_frame(tokens, piece_bytes)
        # Drain any trailing bytes so keep-alive connection stays clean.
        response.read()
        if streamed and event.get('result', {}).get('tokens') != streamed:
            raise RuntimeError('native streamed tokens disagree with terminal receipt')
        if streamed:
            event = {**event, '_streamed_tokens': True}
        if streamed_prefill:
            event = {**event, '_streamed_prefill_tokens': streamed_prefill}
        return event
    return json.loads(response.read().decode('utf-8'))


def _request(config, path, body, on_frame=None):
    timeout = config.get('timeout') or 300
    payload = json.dumps(body).encode()
    full_url = config['url'].rstrip('/') + path
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        req = urllib.request.Request(full_url, payload, {'Content-Type': 'application/json'})
        try:
            response = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as error:
            from .model import is_context_error, ContextLengthExceededError
            raw = error.read().decode(errors='replace')
            if is_context_error(raw, error.code):
                raise ContextLengthExceededError(raw) from None
            if error.code >= 500 or error.code in (408, 429):
                raise ConnectionError(f'native HTTP {error.code}') from None
            raise RuntimeError(f'native HTTP {error.code}: {raw}') from None
        with response:
            return _parse_response(response, body, on_frame)
    parsed = urllib.parse.urlsplit(full_url)
    target = parsed.path + (('?' + parsed.query) if parsed.query else '')
    headers = {'Content-Type': 'application/json', 'Connection': 'keep-alive'}
    for attempt in range(2):
        key, conn, reused = _pooled_connection(parsed.scheme, parsed.hostname, parsed.port, timeout)
        try:
            conn.request('POST', target, body=payload, headers=headers)
            response = conn.getresponse()
        except (http.client.HTTPException, BrokenPipeError, ConnectionResetError, EOFError) as error:
            _drop_connection(key)
            if reused and attempt == 0:
                continue
            raise ConnectionError(f'native HTTP error: {error}') from None
        except OSError:
            _drop_connection(key)
            raise
        try:
            if response.status >= 400:
                from .model import is_context_error, ContextLengthExceededError
                raw = response.read().decode(errors='replace')
                if response.will_close:
                    _drop_connection(key)
                if is_context_error(raw, response.status):
                    raise ContextLengthExceededError(raw) from None
                if response.status >= 500 or response.status in (408, 429):
                    raise ConnectionError(f'native HTTP {response.status}') from None
                raise RuntimeError(f'native HTTP {response.status}: {raw}') from None
            result = _parse_response(response, body, on_frame)
            if response.will_close:
                _drop_connection(key)
            return result
        except BaseException:
            _drop_connection(key)
            raise


def call(config, op, on_frame=None, **body):
    if op=='tokenize':
        payload={'content':body['text'],'add_special':False}
        if body.get('allow_special'):
            payload['allow_special']=True
            # qwen4serve treats these as aliases and reads add_special first.
            if config.get('model', '').lower().split('/')[-1].startswith('qwen4-35b-a3b'):
                payload.pop('add_special')
        return _request(config,'/tokenize',payload)
    if op=='text':return _request(config,'/detokenize',{'tokens':body['tokens']})
    if op=='residents':op='info'
    if op=='render':
        messages=[]
        for original in body['messages']:
            message=dict(original)
            if message.get('tool_calls'):
                calls=[]
                for original_call in message['tool_calls']:
                    function=dict(original_call['function']);args=function.get('arguments',{})
                    if isinstance(args,str):args=json.loads(args)
                    if not isinstance(args,dict):raise ValueError('tool arguments must be an object')
                    calls.append({**original_call,'function':{**function,'arguments':args}})
                message['tool_calls']=calls
            if isinstance(message.get('content'),list):
                message['content']=[part if isinstance(part,dict) and part.get('type')=='text' else
                    {'type':'text','text':'[Non-text input omitted: this model receives text only.]'} for part in message['content']]
            messages.append(message)
        body={**body,'messages':messages}
    started = time.monotonic() if op in ('think', 'prefill') else None
    event=_request(config,config.get('control_path','/control'),{'op':op,**body},on_frame=on_frame if op=='think' else None)
    if event.get('error'):
        from .model import is_context_error,ContextLengthExceededError
        err_text = str(event['error'])
        if is_context_error(err_text):raise ContextLengthExceededError(err_text)
        if err_text.startswith('lost:') or 'requires resident draft state' in err_text or 'attach_draft on a fresh sequence' in err_text:
            raise CacheLost(err_text)
        if 'stdin is unavailable' in err_text or 'stdout closed' in err_text or 'bridge exited' in err_text:
            raise ConnectionError('native control bridge unavailable: ' + err_text)
        raise RuntimeError('native control: '+err_text)
    result=event['result']
    streamed_pf = int(event.get('_streamed_prefill_tokens') or 0)
    if op == 'prefill' and isinstance(result, dict):
        ptok = result.get('prefill_tokens')
        psec = result.get('prefill_seconds')
        if isinstance(ptok, (int, float)) and not isinstance(ptok, bool) and ptok > 0:
            if not isinstance(psec, (int, float)) or isinstance(psec, bool) or psec <= 0:
                elapsed = max(0.0, time.monotonic() - started)
                if elapsed > 0:
                    result = {**result, 'prefill_seconds': elapsed}
        if streamed_pf > 0:
            result = {**result, '_streamed_prefill_tokens': streamed_pf}
    if op == 'think' and isinstance(result, dict):
        ptok = result.get('prefill_tokens')
        psec = result.get('prefill_seconds')
        if type(ptok) is int and ptok > streamed_pf:
            rem = ptok - streamed_pf
            throughput.observe_prefill(
                rem,
                seconds=psec if (streamed_pf == 0 and isinstance(psec, (int, float)) and not isinstance(psec, bool) and psec > 0) else None,
            )
        tokens = result.get('tokens')
        if isinstance(tokens, list) and tokens:
            if not event.get('_streamed_tokens'):
                throughput.observe(len(tokens))
            gen_sec = result.get('generation_seconds')
            if not isinstance(gen_sec, (int, float)) or isinstance(gen_sec, bool) or gen_sec <= 0:
                elapsed = max(0.0, time.monotonic() - started)
                prefill_sec = result.get('prefill_seconds')
                if isinstance(prefill_sec, (int, float)) and not isinstance(prefill_sec, bool) and 0 < prefill_sec < elapsed:
                    elapsed -= prefill_sec
                if elapsed > 0:
                    result = {**result, 'generation_seconds': elapsed}
    if op=='info':
        result={**result,'identity':str(result.get('epoch','')),
                'resident_switch':result.get('experimental_cache_switch') is True}
    return result
