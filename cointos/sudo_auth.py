"""One-shot approvals owned by the controller loop. Never persist a grant."""
import asyncio
from contextlib import closing
from dataclasses import dataclass
import json
import secrets
import time

from aiohttp import web

from . import storage, telegram

SOURCE = 'cointelamateur.telegram'
TTL = 300


def owner(source):
    users = source.get('allowed_users') or []
    if (source.get('id') != SOURCE or not source.get('enabled', True)
            or len(users) != 1 or users != source.get('allowed_chats')
            or 'callback_query' not in source.get('updates', [])):
        raise ValueError('sudo requires the private owner Telegram source with callbacks')
    return users[0]


async def send(source, method, **params):
    def call():
        return telegram.api.request(telegram.credentials(source), method, params, 10)
    try:
        result = await asyncio.to_thread(call)
        if result['ok']:
            return result['result']
    except Exception:
        pass  # Provider errors can contain credentials. Do not forward them.
    raise ValueError('Telegram sudo notification failed; check the owner bot and /start')


@dataclass
class Request:
    description: str
    code: str
    deadline: float
    result: asyncio.Future
    attempts: int = 5


class Approvals:
    def __init__(self):
        self.pending = {}

    def decide(self, key, approve, *, code=None):
        req = self.pending.get(key)
        if not req or req.result.done() or time.monotonic() >= req.deadline:
            return 'Expired or already answered'
        if code is not None and not secrets.compare_digest(req.code, code):
            req.attempts -= 1
            if req.attempts > 0:
                return 'Incorrect code'
            approve = False
        req.result.set_result(approve)
        return 'Approved' if approve else 'Denied'

    def listing(self):
        return [{'id': key, 'command': req.description}
                for key, req in self.pending.items()
                if not req.result.done() and time.monotonic() < req.deadline]

    async def request(self, source, body):
        chat = owner(source)
        args = body['argv']
        if not isinstance(args, list) or not args or not all(isinstance(x, str) for x in args):
            raise ValueError('expected sudo command arguments')
        description = json.dumps({'cwd': body['cwd'], 'argv': args}, ensure_ascii=True)
        if len(description) > 3400:
            raise ValueError('command too long for complete Telegram review')
        key = secrets.token_urlsafe(18)
        code = f'{secrets.randbelow(10**8):08d}'
        req = Request(description, code, time.monotonic() + TTL, asyncio.get_running_loop().create_future())
        self.pending[key] = req
        try:
            await send(source, 'sendMessage', chat_id=chat, protect_content=True,
                       text=f'CointOS sudo · root access · 5 min\n{description}\nDashboard code: {code}',
                       reply_markup={'inline_keyboard': [[
                           {'text': label, 'callback_data': f'sudo:{action}:{key}'}
                           for label, action in [('Authenticate', 'yes'), ('Deny', 'no')]]]})
            try:
                return await asyncio.wait_for(req.result, req.deadline - time.monotonic())
            except TimeoutError:
                raise ValueError('sudo approval expired after five minutes') from None
        finally:
            self.pending.pop(key, None)

    async def callbacks(self, source, observations):
        remaining = []
        for item in observations:
            payload = item['payload']
            event = payload.get('event') or {}
            data = event.get('data', '') if isinstance(event, dict) else ''
            if item['type'] != 'telegram.callback_query' or not data.startswith('sudo:'):
                remaining.append(item)
                continue
            try:
                user = owner(source)
                _, action, key = data.split(':')
                message = event.get('message') or {}
                if (action not in ('yes', 'no') or payload.get('route') != 'bound'
                        or event['from']['id'] != user or message['chat']['id'] != user):
                    continue
                answer = self.decide(key, action == 'yes')
                await send(source, 'answerCallbackQuery', callback_query_id=event['id'], text=answer)
            except (KeyError, ValueError):
                # An expired Telegram acknowledgement cannot undo a decision.
                continue
        return remaining


async def handle(service, request, body, admin):
    approvals = service.setdefault('sudo_approvals', Approvals())
    headers = {'Cache-Control': 'no-store'}
    if request.path == '/sudo/request':
        if not admin or request.method != 'POST':
            raise web.HTTPForbidden()
        with closing(storage.reader(service['root'])) as db:
            source = storage.get(db, 'sources', SOURCE) or {}
        approved = await approvals.request(source, body)
        return web.json_response({'approved': approved}, headers=headers)
    if request.method == 'GET':
        return web.json_response(approvals.listing(), headers=headers)
    if request.method != 'POST':
        raise web.HTTPMethodNotAllowed(request.method, ['GET', 'POST'])
    code = body.get('code')
    if not isinstance(code, str) or not code.isascii() or not isinstance(body.get('approve'), bool):
        raise ValueError('expected approval decision and Telegram code')
    result = approvals.decide(body['id'], body['approve'], code=code)
    return web.json_response({'result': result}, headers=headers)
