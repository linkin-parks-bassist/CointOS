import tempfile
import unittest
from aiohttp.test_utils import TestClient, TestServer
from cointos_scheduler import service

class LargeRequest(unittest.IsolatedAsyncioTestCase):
    async def test_normal_context_body_is_not_rejected_at_one_megabyte(self):
        with tempfile.TemporaryDirectory() as root:
            app=service.application(root, {'backends':{}}, 'http://127.0.0.1')
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/instances',json={'backend':'missing','text':'x'*1200000},headers={'Authorization':'Bearer '+app['service']['token']})
                self.assertEqual(response.status,400)
                self.assertIn('backend',(await response.json())['error'])
