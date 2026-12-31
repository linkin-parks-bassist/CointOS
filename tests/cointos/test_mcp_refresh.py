"""Standard MCP invalidation, with generated catalogs and no model execution."""
import errno
import io
import json
import os
import threading
import unittest
from urllib.error import URLError
from unittest.mock import patch
from cointos import mcp, telegram_api


class ToolRefresh(unittest.TestCase):
    def test_durable_event_cursor_survives_transient_gap_and_duplicate(self):
        stop=threading.Event();messages=[]
        def broken_stream(after):
            yield {'seq':11,'type':'unrelated'}
            raise OSError('controller restarting')
        streams=iter([broken_stream(10),iter([{'seq':11,'type':'tools.changed'},{'seq':12,'type':'tools.changed'}])])
        def send(message):messages.append(message);stop.set()
        with patch.dict(os.environ,{'COINTOS_URL':'http://generated','COINTOS_TOKEN':'generated'}),patch.object(mcp,'call',return_value={'version':'one','seq':10}) as call,patch.object(mcp,'tool_events',side_effect=lambda after:next(streams)) as events:
            mcp.watch_tools(stop,send,interval=0)
        self.assertEqual(messages,[{'jsonrpc':'2.0','method':'notifications/tools/list_changed'}])
        call.assert_called_once()
        self.assertEqual([item.args[0] for item in events.call_args_list],[10,11])

    def test_initialize_advertises_capability_and_lists_fresh_canonical_catalog(self):
        result=mcp.respond({'method':'initialize'})
        self.assertTrue(result['capabilities']['tools']['listChanged'])
        with patch.dict(os.environ,{'COINTOS_URL':'http://generated','COINTOS_TOKEN':'generated'}),patch.object(mcp,'call',side_effect=[[{'name':'old'}],[{'name':'old'},{'name':'new'}]]):
            self.assertEqual(len(mcp.respond({'method':'tools/list'})['tools']),1)
            self.assertEqual(len(mcp.respond({'method':'tools/list'})['tools']),2)

    def test_tool_call_retries_refused_connection_and_replays_durable_message(self):
        request = {'method': 'tools/call', 'params': {
            'name': 'send_message', 'arguments': {'to': 'generated', 'text': 'fixture'},
        }}
        refused = URLError(ConnectionRefusedError(errno.ECONNREFUSED, 'connection refused'))
        with (
            patch.dict(os.environ, {'COINTOS_URL': 'http://generated'}),
            patch.object(mcp, 'call', side_effect=[refused, {'accepted': True}]) as call,
            patch.object(mcp.time, 'sleep'),
        ):
            self.assertEqual(json.loads(mcp.respond(request, 'token')['content'][0]['text']), {'accepted': True})
            self.assertEqual(call.call_args_list[0], call.call_args_list[1])
        with (
            patch.dict(os.environ, {'COINTOS_URL': 'http://generated'}),
            patch.object(mcp, 'call', side_effect=[ConnectionResetError('connection reset'), {'accepted': True}]) as call,
            patch.object(mcp.time, 'sleep'),
        ):
            self.assertFalse(mcp.respond(request, 'token').get('isError', False))
            self.assertEqual(call.call_args_list[0],call.call_args_list[1])
            self.assertTrue(call.call_args.args[3]['id'])
        request['params']['name']='spawn_ephemeral'
        with patch.dict(os.environ, {'COINTOS_URL':'http://generated'}),patch.object(mcp,'call',side_effect=ConnectionResetError('ambiguous')) as call:
            self.assertTrue(mcp.respond(request,'token')['isError'])
            call.assert_called_once()

    def test_stdio_stops_watcher_on_eof_and_writes_atomic_lines(self):
        source='\n'.join(json.dumps(item) for item in [{'id':1,'method':'initialize'},{'method':'notifications/initialized'},{'id':2,'method':'ping'}])+'\n'
        output=io.StringIO();finished=threading.Event()
        def watch(stop,send):
            send({'jsonrpc':'2.0','method':'notifications/tools/list_changed'})
            stop.wait(2);finished.set()
        with patch.object(mcp.sys,'stdin',io.StringIO(source)),patch.object(mcp.sys,'stdout',output),patch.object(mcp,'watch_tools',side_effect=watch):
            mcp.main()
        self.assertTrue(finished.is_set())
        messages=[json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(messages),3)
        self.assertEqual({item['id'] for item in messages if 'id' in item},{1,2})

    def test_messaging_tool_descriptions_distinguish_shared_and_backend_specific_primitives(self):
        tools = {item['name']: item['description'] for item in mcp.TOOLS}
        self.assertIn('Backend-agnostic', tools['reply'])
        self.assertIn('Hub/dashboard-chat', tools['reply'])
        self.assertIn('Telegram-specific', tools['reply'])
        self.assertIn('reply_to', tools['reply'])
        self.assertIn('Backend-agnostic', tools['send_message'])
        self.assertIn('dashboard/Hub mailbox', tools['send_message'])
        self.assertIn('mailbox:dashboard-chat', tools['send_message'])
        self.assertIn('does NOT mark received messages handled', tools['send_message'])
        self.assertIn('Hub/dashboard-chat-specific', tools['read_attachment'])
        self.assertIn('telegram_download_file', tools['read_attachment'])
        self.assertIn('Backend-agnostic', tools['attachment_route'])
        self.assertIn('Hub/dashboard-chat or Telegram', tools['attachment_route'])
        self.assertIn('Telegram-specific', telegram_api.DISCOVERY['function']['description'])
        self.assertIn('reply and send_message', telegram_api.DISCOVERY['function']['description'])
        self.assertIn('Telegram-specific', telegram_api.DOWNLOAD['function']['description'])
        self.assertIn('read_attachment', telegram_api.DOWNLOAD['function']['description'])
        photo_desc = telegram_api.declaration('sendPhoto')['function']['description']
        self.assertIn('Telegram-specific', photo_desc)
        self.assertIn('does not mark received Telegram messages handled', photo_desc)
