import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
from aiohttp import web,ClientSession,CookieJar
from cointos import service
from tests.cointos.test_events import start

class DashboardSession(unittest.IsolatedAsyncioTestCase):
    async def test_one_time_login_scoped_cookie_origin_and_logout(self):
        state={'token':'generated-controller-secret','url':'http://placeholder'}
        app=web.Application();app['service']=state;app.router.add_route('*','/{tail:.*}',service.handle)
        runner,url=await start(app);state['url']=url
        try:
            async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as http:
                async with http.post(url+'/dashboard/tickets',json={},headers={'Authorization':'Bearer generated-controller-secret'}) as response:
                    self.assertEqual(response.status,200);ticket=await response.json()
                self.assertNotIn(state['token'],ticket['url'])
                async with http.get(ticket['url'],allow_redirects=False) as response:
                    self.assertEqual(response.status,303)
                    cookie=response.cookies['agent_dashboard'];self.assertTrue(cookie['httponly']);self.assertEqual(cookie['samesite'],'Strict')
                async with http.get(ticket['url'],allow_redirects=False) as response:self.assertEqual(response.status,401)
                with patch.object(service.dashboard,'snapshot',new=AsyncMock(return_value={'counts':{'identities':3}})):
                    async with http.get(url+'/dashboard/data') as response:
                        self.assertEqual(response.status,200);self.assertTrue((await response.json())['can_control'])
                async with http.get(url+'/identities') as response:self.assertEqual(response.status,401)
                async with http.post(url+'/dashboard/control/generated/pause',json={'id':'x'},headers={'Origin':'https://example.invalid'}) as response:self.assertEqual(response.status,403)
                async with http.post(url+'/dashboard/logout',headers={'Origin':url}) as response:self.assertEqual(response.status,200)
                with patch.object(service.dashboard,'snapshot',new=AsyncMock(return_value={'counts':{'identities':3}})):
                    async with http.get(url+'/dashboard/data') as response:
                        self.assertEqual(response.status,200);self.assertFalse((await response.json())['can_control'])
                async with http.post(url+'/dashboard/control/generated/pause',json={'id':'unauthenticated'},headers={'Origin':url}) as response:
                    self.assertIn(response.status,(401,403))
        finally:await runner.cleanup()
