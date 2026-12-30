"""One-shot approvals owned by the controller loop. Never persist a grant."""
import asyncio
from contextlib import closing
from dataclasses import dataclass
import logging
import shlex
import secrets
import time

from aiohttp import web

from . import chat, storage

TTL = 300


@dataclass
class Request:
    details: dict
    deadline: float
    result: asyncio.Future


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
        raise ValueError('command too long for complete review')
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
        self.receipts[key] = f'{status} by {actor} · {time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}'
        if len(self.receipts) > 32:
            self.receipts.pop(next(iter(self.receipts)))
        req.result.set_result(approve)
        return status

    def listing(self):
        return [{'id': key, **req.details}
                for key, req in self.pending.items()
                if not req.result.done() and time.monotonic() < req.deadline]

    async def request(self, body, notify=None):
        details = review(body)
        key = secrets.token_urlsafe(18)
        req = Request(details, time.monotonic() + TTL, asyncio.get_running_loop().create_future())
        self.pending[key] = req
        try:
            if notify:
                await notify()
            try:
                return await asyncio.wait_for(req.result, req.deadline - time.monotonic())
            except TimeoutError:
                raise ValueError('sudo approval expired after five minutes') from None
        finally:
            self.pending.pop(key, None)


async def notify_hub(service):
    # Only the signed-in review surfaces should see argv, cwd and the decision ID.
    from .service import _hub_send
    try:
        with closing(storage.reader(service['root'])) as db:
            if not storage.get(db, 'identities', 'cointelamateur'):
                return
        await _hub_send(service, 'cointelamateur', {
            'to': chat.ADDRESS,
            'text': 'CointOS: Tap “Review root access” in Hub within five minutes to review a sudo request.',
        })
    except Exception:
        logging.exception('Hub alert failed; sudo review remains available in Hub and dashboard')


async def handle(service, request, body, admin):
    approvals = service.setdefault('sudo_approvals', Approvals())
    headers = {'Cache-Control': 'no-store'}
    if request.path == '/sudo/request':
        if not admin or request.method != 'POST':
            raise web.HTTPForbidden()
        approved = await approvals.request(body, lambda: notify_hub(service))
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
