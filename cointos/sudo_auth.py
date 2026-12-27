"""One-shot approvals owned by the controller loop. Never persist a grant."""
import asyncio
from contextlib import closing
from dataclasses import dataclass
import logging
import shlex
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
    details: dict
    deadline: float
    result: asyncio.Future
    receipt: str = 'Expired'


def review(body):
    args = body['argv']
    if not isinstance(args, list) or not args or not all(isinstance(x, str) for x in args):
        raise ValueError('expected sudo command arguments')
    reason = body.get('reason', 'No reason was given.')
    agent = body.get('agent', 'Unknown requester')
    if not all(isinstance(x, str) and x.strip() and x.isprintable()
               for x in (agent, reason, body['cwd'])):
        raise ValueError('expected a non-empty, single-line agent, reason and cwd')
    command = ' '.join(shlex.quote(x) if x.isprintable() else ascii(x) for x in args)
    text = f"{agent} requests root access\nCommand: {command}\nDirectory: {body['cwd']}\nWhy: {reason}"
    if len(text.encode('utf-16-le')) > 7600:
        raise ValueError('command too long for complete Telegram review')
    return dict(agent=agent, command=command, cwd=body['cwd'], reason=reason, text=text)


class Approvals:
    def __init__(self):
        self.pending = {}
        # Display receipts only: never consult these to authorize execution.
        self.receipts = {}

    def decide(self, key, approve, *, actor='Controller'):
        req = self.pending.get(key)
        if not req or req.result.done() or time.monotonic() >= req.deadline:
            return 'Expired or already answered'
        status = 'Approved' if approve else 'Denied'
        req.receipt = f'{status} by {actor} · {time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}'
        self.receipts[key] = req.receipt
        if len(self.receipts) > 32:
            self.receipts.pop(next(iter(self.receipts)))
        req.result.set_result(approve)
        return status

    def listing(self):
        return [{'id': key, **req.details}
                for key, req in self.pending.items()
                if not req.result.done() and time.monotonic() < req.deadline]

    async def request(self, source, body):
        chat = owner(source)
        details = review(body)
        key = secrets.token_urlsafe(18)
        req = Request(details, time.monotonic() + TTL, asyncio.get_running_loop().create_future())
        self.pending[key] = req
        message = None
        try:
            message = await send(source, 'sendMessage', chat_id=chat, protect_content=True,
                       text='CointOS sudo · 5 min\n' + details['text'],
                       link_preview_options={'is_disabled': True},
                       reply_markup={'inline_keyboard': [[
                           {'text': label, 'callback_data': f'sudo:{action}:{key}'}
                           for label, action in [('Approve', 'yes'), ('Deny', 'no')]]]})
            try:
                return await asyncio.wait_for(req.result, req.deadline - time.monotonic())
            except TimeoutError:
                raise ValueError('sudo approval expired after five minutes') from None
        finally:
            self.pending.pop(key, None)
            if message:
                try:
                    await send(source, 'editMessageText', chat_id=chat, message_id=message['message_id'],
                               text=req.receipt + '\n\n' + details['text'],
                               link_preview_options={'is_disabled': True}, reply_markup={'inline_keyboard': []})
                except ValueError:
                    logging.warning('Could not update Telegram sudo card')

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
                answer = self.decide(key, action == 'yes', actor=f'owner (Telegram {user})')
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
    # Local dashboard controls can be enabled without login. A root decision
    # requires the operator session issued by cointos-dashboard even then.
    from .dashboard_session import COOKIE
    if not admin and service.get('dashboard_sessions', {}).get(request.cookies.get(COOKIE), 0) <= time.time():
        raise web.HTTPUnauthorized()
    return decision(approvals, request, body, 'controller admin' if admin else 'owner (dashboard)')


def decision(approvals, request, body, actor):
    method = request.method
    headers = {'Cache-Control': 'no-store'}
    if method == 'GET':
        if request.query.get('receipts') == '1':
            return web.json_response({'pending': approvals.listing(), 'receipts': approvals.receipts}, headers=headers)
        return web.json_response(approvals.listing(), headers=headers)
    if method != 'POST':
        raise web.HTTPMethodNotAllowed(method, ['GET', 'POST'])
    if not isinstance(body.get('approve'), bool) or not isinstance(body.get('id'), str):
        raise ValueError('expected approval decision and request id')
    result = approvals.decide(body['id'], body['approve'], actor=actor)
    return web.json_response({'result': result}, headers=headers)
