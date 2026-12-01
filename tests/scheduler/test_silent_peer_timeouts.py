"""Silent upstreams release their calls; streaming activity has no fixed total deadline."""
import asyncio
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch,MagicMock
from aiohttp import web
from cointos_scheduler import model,native_http,control_socket


class SilentPeers(unittest.IsolatedAsyncioTestCase):
    async def test_native_and_openai_http_silence_times_out(self):
        release=asyncio.Event()
        async def silent(request):
            await request.read()
            response=web.StreamResponse(headers={'Content-Type':'application/json'})
            await response.prepare(request)
            await release.wait()
            return response
        app=web.Application();app.router.add_post('/control',silent);app.router.add_post('/v1/chat/completions',silent)
        runner=web.AppRunner(app);await runner.setup();site=web.TCPSite(runner,'127.0.0.1',0);await site.start()
        url='http://127.0.0.1:'+str(site._server.sockets[0].getsockname()[1])
        try:
            with self.assertRaises(TimeoutError):
                await asyncio.to_thread(native_http.call,{'url':url,'timeout':.02},'info')
            async def emit(chunk):pass
            with self.assertRaises(TimeoutError):
                await model.forward({'url':url+'/v1','model':'generated','read_timeout':.02},
                                    {'messages':[],'stream':True},emit)
        finally:
            release.set();await runner.cleanup()

    def test_native_defaults_are_bounded_without_a_backend_timeout(self):
        connection=MagicMock();connection.makefile.return_value.__enter__.return_value=[b'{"result":{}}\n']
        with patch.object(control_socket.socket,'socket') as constructor:
            constructor.return_value.__enter__.return_value=connection
            self.assertEqual(control_socket.call({'socket':'/generated'},'info'),{})
            self.assertEqual(connection.settimeout.call_args.args,(300,))
        response=MagicMock();response.__enter__.return_value=response
        response.headers.get_content_type.return_value='application/json';response.read.return_value=b'{"result":{}}'
        with patch.object(native_http.urllib.request,'urlopen',return_value=response) as opened:
            native_http.call({'url':'http://generated'},'info')
            self.assertEqual(opened.call_args.kwargs['timeout'],300)
