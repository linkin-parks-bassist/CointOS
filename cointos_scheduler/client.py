"""Public HTTP client; consumers never import scheduler or storage internals."""
import base64
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request


def native_message_id(request_id):
    encoded = json.dumps(request_id, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode()
    return 'msg_' + hashlib.sha256(encoded).hexdigest()[:32]


def opencode(url, password, action, body=None, method=None, *, timeout=None):
    """Call the native API of an independently owned OpenCode server."""
    authorization = base64.b64encode(('opencode:' + password).encode()).decode()
    request = urllib.request.Request(url + '/api/' + action,
        None if body is None else json.dumps(body).encode(),
        {'Authorization': 'Basic ' + authorization, 'Content-Type': 'application/json'}, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def call(url, token, action, body=None, *, timeout=30):
    request = urllib.request.Request(url.rstrip('/') + '/' + action.lstrip('/'),
        None if body is None else json.dumps(body).encode(),
        {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            detail = json.load(error).get('error', 'request refused')
        except (OSError, ValueError):
            detail = 'request refused'
        raise ValueError(f'HTTP {error.code}: {detail}') from None


def outputs(url, token, instance, after=0):
    return call(url, token, 'instances/' + urllib.parse.quote(instance, safe='') + '/events?after=' + str(after))


def watch(url, token, instance, after=0):
    action = 'instances/' + urllib.parse.quote(instance, safe='') + '/events?follow=1&after=' + str(after)
    request = urllib.request.Request(url.rstrip('/') + '/' + action, headers={'Authorization': 'Bearer ' + token})
    with urllib.request.urlopen(request, timeout=None) as response:
        for line in response:
            if line.startswith(b'data:'):
                yield json.loads(line[5:])


def inputs(url, token, instance, text, *, id=None, context=None, mode='inject', timeout=30):
    payload = {'text': text, 'mode': mode}
    if id is not None:
        payload['id'] = id
    if context is not None:
        payload['context'] = context
    return call(url, token, 'instances/' + urllib.parse.quote(instance, safe='') + '/inputs', payload, timeout=timeout)


input = inputs


def transcript(url, token, instance, *, timeout=30):
    return call(url, token, 'instances/' + urllib.parse.quote(instance, safe='') + '/transcript', timeout=timeout)
