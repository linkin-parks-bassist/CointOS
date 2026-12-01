import unittest
from unittest.mock import AsyncMock,patch
from aiohttp import ClientSession,web
from cointos import service
from tests.cointos.test_events import start


class UpstreamErrorStatus(unittest.IsolatedAsyncioTestCase):
    async def test_wait_reattachment_can_distinguish_outage_from_invalid_arguments(self):
        app=web.Application();app['service']={'token':'generated','url':'http://generated'}
        app.router.add_route('*','/{tail:.*}',service.handle)
        runner,url=await start(app)
        try:
            async with ClientSession(headers={'Authorization':'Bearer generated'}) as http:
                for error,expected,text in [('HTTP 503: generated unavailable',503,'generated unavailable'),
                                             ('HTTP 429: generated retry later',429,'generated retry later'),
                                             ('invalid generated argument',400,'invalid generated argument')]:
                    with patch.object(service,'runtime',new=AsyncMock(side_effect=ValueError(error))):
                        # The dashboard snapshot degrades gracefully, so probe a route that relays runtime errors.
                        async with http.post(url+'/backends/discover',json={}) as response:
                            self.assertEqual(response.status,expected)
                            self.assertEqual((await response.json())['error'],text)
        finally:await runner.cleanup()
