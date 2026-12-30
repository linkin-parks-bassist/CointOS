"""Translate native session messages into CointOS display parts, independent of the engine."""
from datetime import datetime, timezone
import json


def _payload(kind, value, **fields):
    # Encoding structured values here keeps integer precision and original keys even
    # on clients whose JSON parser would coerce a large integer to a double.
    if isinstance(value, str):
        return dict(kind=kind, text=value, encoding='text', **fields)
    return dict(kind=kind, text=json.dumps(value, ensure_ascii=False, indent=2), encoding='json', **fields)


def _parts(message, role):
    if role in ('idle', 'running', 'paused', 'stopped'):
        yield _payload('text', role)
        return
    if role == 'model-switched':
        model = message.get('model') or {}
        if isinstance(model, dict):
            model = '/'.join(str(model[key]) for key in ('providerID', 'id') if model.get(key))
        yield _payload('text', 'Model · ' + str(model))
    content = message.get('parts') or message.get('content') or []
    if not isinstance(content, list):
        content = [content]
    if message.get('text') and not any(
        (p.get('text') if isinstance(p, dict) else p) == message['text'] for p in content
    ):
        yield _payload('text', message['text'])
    if role not in ('user', 'assistant', 'model-switched') and not content and not message.get('text'):
        detail = {k: v for k, v in message.items() if k not in ('id', 'time', 'native', 'info', 'error')}
        if detail:
            yield _payload('text', detail)
    for part in content:
        if not isinstance(part, dict):
            yield _payload('text', part)
            continue
        kind = part.get('type')
        if kind in ('text', 'reasoning', 'thinking'):
            yield _payload('text' if kind == 'text' else 'reasoning', part.get('text') or '')
        elif kind in ('tool', 'tool-invocation', 'tool_call', 'tool-call', 'tool_result', 'tool-result'):
            state = part.get('state') or {}
            name = part.get('name') or part.get('tool') or part.get('toolName') or 'tool'
            call = dict(name=name, status=state.get('status') or part.get('status') or '',
                        title=state.get('title') or part.get('title') or '')
            if part.get('id'):
                call['id'] = part['id']
            for source, key in ((state, 'input'), (part, 'input'), (part, 'args'), (state, 'text')):
                if key in source:
                    yield _payload('tool-call', source[key], **call)
                    break
            else:
                yield dict(kind='tool-call', **call)
            for source, key in ((state, 'output'), (state, 'content'), (part, 'output'), (part, 'result'), (part, 'content')):
                if key in source:
                    value = source[key]
                    result = _payload('error' if part.get('isError') else 'tool-output', value)
                    if key == 'content' and isinstance(value, list) and value and all(
                        isinstance(p, dict) and set(p) == {'type', 'text'} and p['type'] == 'text'
                        and isinstance(p['text'], str) for p in value
                    ):
                        result['display'] = [p['text'] for p in value]
                    yield result
            if 'error' in state or 'error' in part:
                yield _payload('error', state.get('error', part.get('error')))
        else:
            # Preserve unfamiliar display content without forwarding provider envelopes.
            yield _payload(kind if kind in ('file', 'error') else 'text',
                           {k: v for k, v in part.items() if k != 'native'})
    error = message.get('error') or (message.get('info') or {}).get('error')
    if error:
        yield _payload('error', error)


def _turn(message):
    info = message.get('info') or {}
    role = message.get('type') or message.get('role') or info.get('role') or 'system'
    created = (message.get('time') or info.get('time') or {}).get('created', message.get('at'))
    timestamp = ''
    if isinstance(created, (int, float)):
        seconds = created / 1000 if created > 1e12 else created
        timestamp = datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')
    return {'role': role if role in ('user', 'assistant') else 'system', 'timestamp': timestamp,
            'parts': list(_parts(message, role))}


def transcript_page(execution, messages, start, end):
    """The Hub cursor counts earlier turns, including any empty turn still in progress."""
    return {'format': 'cointos.transcript.v1', 'execution': execution, 'cursor': start, 'total': len(messages),
            'messages': [_turn(message) for message in messages[start:end]]}
