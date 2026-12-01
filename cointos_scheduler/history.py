"""Versioned retained-history imports; importing history never executes it."""
import hashlib
import json
import math
from . import store


def validate(value):
    if not isinstance(value, dict):
        raise ValueError('history must be a versioned object')
    if value.get('format') == 'openai-text.v1':
        messages = value.get('messages')
        if not isinstance(messages, list):
            raise ValueError('history messages must be a list')
        for item in messages:
            if item.get('role') not in ('user', 'assistant') or not isinstance(item.get('content'), str):
                raise ValueError('text history accepts only completed user/assistant messages; tool histories need a native export')
            at = item.get('at', 0)
            if isinstance(at, bool) or not isinstance(at, (float, int)) or not math.isfinite(at) or at < 0:
                raise ValueError('history timestamps must be finite and nonnegative')
    elif value.get('format') == 'opencode.projected.v1':
        data = value.get('data', {})
        if not isinstance(data.get('info'), dict) or not isinstance(data.get('messages'), list):
            raise ValueError('invalid native session export')
        if data['info'].get('parentID') or data['info'].get('fork'):
            raise ValueError('import related native sessions together before importing a fork')
    else:
        raise ValueError('unsupported history format')
    return value


def projection(value, instance):
    validate(value)
    directory = instance['station']['directory']
    if value['format'] == 'opencode.projected.v1':
        data = json.loads(json.dumps(value['data']))
        data['info'].update(id=instance['session'], location={'directory': directory})
        return data
    tokens = {'input': 0, 'output': 0, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}
    messages = []
    for index, item in enumerate(value['messages']):
        at = item.get('at', index) * 1000
        message = {'id': 'msg_' + store.digest([instance['session'], index, item])[:32],
            'time': {'created': at}, 'type': item['role']}
        if item['role'] == 'user':
            message['text'] = item['content']
        else:
            message.update(agent='build', model={'providerID': 'runtime', 'id': 'default'},
                content=[{'type': 'text', 'text': item['content']}], finish='stop', cost=0, tokens=tokens)
            message['time']['completed'] = at
        messages.append(message)
    return {'info': {'id': instance['session'], 'projectID': hashlib.sha1(directory.encode()).hexdigest(),
        'cost': 0, 'tokens': tokens, 'time': {'created': 0, 'updated': 0},
        'title': instance.get('title', instance['id']), 'location': {'directory': directory}}, 'messages': messages}
