"""Call in-process aiohttp fixture apps directly instead of over loopback HTTP.

Quick-test harnesses host fake schedulers as aiohttp apps with one catch-all
route and point CointOS at them by URL. CointOS reaches them through
`service.runtime`, which runs the blocking HTTP client in a thread. That is a
thread hop plus a TCP round trip (~2 ms) per call, dozens of times per test.

`install()` records each catch-all handler and the URL its site serves, and
`runtime()` dispatches a CointOS runtime call straight into that handler with a
minimal request object: same method, path, query, authorization and JSON body,
and the same `HTTP <code>: <error>` failures the real client raises. Anything
not served by a recorded fixture still goes over real HTTP, and streaming
endpoints are untouched because they do not go through `service.runtime`.
"""
import json
import urllib.parse

from aiohttp import web

_HANDLERS = {}   # id(router) -> catch-all handler
_SITES = {}      # base URL -> router


class _Request:
    def __init__(self, method, action, token, body):
        path, _, query = action.partition('?')
        self.method = method
        self.path = '/' + path.lstrip('/')
        self.query_string = query
        self.query = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
        self.rel_url = urllib.parse.urlsplit(self.path + ('?' + query if query else ''))
        self.headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        self.match_info = {'tail': self.path.lstrip('/')}
        self.can_read_body = body is not None
        self.body_exists = body is not None
        self._body = body

    async def json(self):
        return self._body

    async def read(self):
        return b'' if self._body is None else json.dumps(self._body).encode()

    async def text(self):
        return '' if self._body is None else json.dumps(self._body)


def _failure(status, text):
    try:
        detail = json.loads(text).get('error', 'request refused')
    except (TypeError, ValueError, AttributeError):
        detail = 'request refused'
    return ValueError(f'HTTP {status}: {detail}')


def install(monkeypatch):
    real_add_route = web.UrlDispatcher.add_route
    real_start = web.TCPSite.start

    def add_route(self, method, path, handler, *args, **kwargs):
        # Only test-defined fakes; real service apps need genuine aiohttp requests.
        if method == '*' and path == '/{tail:.*}' and getattr(handler, '__module__', '').startswith('tests.'):
            _HANDLERS[id(self)] = handler
        return real_add_route(self, method, path, handler, *args, **kwargs)

    async def start(self):
        await real_start(self)
        router = self._runner.app.router if getattr(self._runner, 'app', None) is not None else None
        if router is not None and id(router) in _HANDLERS:
            _SITES[self.name.rstrip('/')] = router

    monkeypatch.setattr(web.UrlDispatcher, 'add_route', add_route)
    monkeypatch.setattr(web.TCPSite, 'start', start)


def handler_for(url):
    router = _SITES.get((url or '').rstrip('/'))
    return _HANDLERS.get(id(router)) if router is not None else None


async def call(handler, action, token, body):
    request = _Request('GET' if body is None else 'POST', action, token, body)
    try:
        response = await handler(request)
    except web.HTTPException as error:
        raise _failure(error.status, error.text) from None
    if response.status >= 400:
        raise _failure(response.status, response.text)
    return json.loads(response.text) if response.text else None


def reset():
    _HANDLERS.clear()
    _SITES.clear()
