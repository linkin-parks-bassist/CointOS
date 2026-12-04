"""Explicit desktop mode authorizes only canonical loopback dashboard requests."""
import unittest
from unittest.mock import AsyncMock, patch
from aiohttp import web, ClientSession
from cointos import dashboard_session, service
from tests.cointos.test_events import start


class LocalDashboardControls(unittest.IsolatedAsyncioTestCase):
    async def test_local_operator_needs_no_cookie_and_other_admin_routes_stay_private(self):
        state={'token':'generated-secret','url':'http://placeholder','config':{'dashboard_local_controls':True}}
        app=web.Application();app['service']=state;app.router.add_route('*','/{tail:.*}',service.handle)
        runner,url=await start(app);state['url']=url
        try:
            with patch.object(service.dashboard,'snapshot',new=AsyncMock(return_value={'counts':{}})), patch.object(service,'control_identity',new=AsyncMock()) as control:
                async with ClientSession() as http:
                    async with http.get(url+'/dashboard/data') as response:
                        self.assertEqual(response.status,200);self.assertTrue((await response.json())['can_control'])
                    async with http.post(url+'/dashboard/control/generated/pause',json={'id':'pause'},headers={'Origin':url}) as response:self.assertEqual(response.status,200)
                    control.assert_awaited_once()
                    async with http.get(url+'/identities') as response:self.assertEqual(response.status,401)
                    async with http.post(url+'/dashboard/control/generated/resume',json={'id':'resume'},headers={'Origin':'http://foreign.invalid'}) as response:self.assertEqual(response.status,403)
                    self.assertEqual(control.await_count,1)
                    for host in ('foreign.invalid:'+url.rsplit(':',1)[1], '127.0.0.1:1', 'localhost.evil:'+url.rsplit(':',1)[1]):
                        async with http.get(url+'/dashboard/data',headers={'Host':host}) as response:
                            self.assertEqual(response.status,200);self.assertFalse((await response.json())['can_control'])
                        async with http.post(url+'/dashboard/control/generated/resume',json={'id':'forged'},headers={'Host':host,'Origin':'http://'+host}) as response:self.assertEqual(response.status,401)
        finally:await runner.cleanup()

    async def test_alert_dismissal_needs_dashboard_control_and_a_matching_origin(self):
        state={'token':'generated-secret','url':'http://placeholder','config':{'dashboard_local_controls':True}}
        app=web.Application();app['service']=state;app.router.add_route('*','/{tail:.*}',service.handle)
        runner,url=await start(app);state['url']=url
        body={'types':['service.unresponsive'],'until':100.0}
        try:
            with patch.object(service.dashboard,'dismiss_alerts',return_value={'dismissed':body['types'],'until':100.0}) as dismiss:
                async with ClientSession() as http:
                    async with http.post(url+'/dashboard/alerts/dismiss',json=body,headers={'Origin':url}) as response:
                        self.assertEqual(response.status,200);self.assertEqual((await response.json())['dismissed'],body['types'])
                    dismiss.assert_called_once_with(state,body)
                    async with http.post(url+'/dashboard/alerts/dismiss',json=body,headers={'Origin':'http://foreign.invalid'}) as response:self.assertEqual(response.status,403)
                    host='foreign.invalid:'+url.rsplit(':',1)[1]
                    async with http.post(url+'/dashboard/alerts/dismiss',json=body,headers={'Host':host,'Origin':'http://'+host}) as response:self.assertEqual(response.status,401)
                    self.assertEqual(dismiss.call_count,1)
        finally:await runner.cleanup()

    async def test_mode_is_opt_in_and_remote_or_non_dashboard_requests_are_not_authorized(self):
        from types import SimpleNamespace
        request=SimpleNamespace(remote='127.0.0.1',path='/dashboard/control/a/pause',host='127.0.0.1:4222',scheme='http',cookies={})
        state={'url':'http://127.0.0.1:4222','config':{}}
        self.assertFalse(dashboard_session.authorized(state,request))
        state['config']['dashboard_local_controls']=True
        self.assertTrue(dashboard_session.authorized(state,request))
        request.remote='192.0.2.1';self.assertFalse(dashboard_session.authorized(state,request))
        request.remote='127.0.0.1';request.path='/identities';self.assertFalse(dashboard_session.authorized(state,request))
