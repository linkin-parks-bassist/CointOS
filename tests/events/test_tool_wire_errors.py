"""Generated tool replies retain effects/errors with bounded ordinary calls and unbounded event waits."""
import json
import os
import unittest
from unittest.mock import patch
from agent_events import mcp, telegram_api


class ToolWireErrors(unittest.TestCase):
    def invoke(self, name, result):
        with patch.dict(os.environ, {'AGENT_EVENTS_URL': 'http://generated', 'AGENT_EVENTS_TOKEN': 'generated'}), patch.object(mcp, 'call', return_value=result) as call:
            reply = mcp.respond({'method': 'tools/call', 'params': {'name': name, 'arguments': {}}})
        self.assertEqual(call.call_args.kwargs['timeout'],120)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(json.loads(reply['content'][0]['text']), result)
        return reply

    def test_explicit_telegram_refusal_is_mcp_error_with_original_json(self):
        reply = self.invoke('telegram_sendPhoto', {'ok': False, 'error': 'generated Telegram refusal', 'error_code': 400})
        self.assertTrue(reply['isError'])

    def test_successful_send_download_and_ordinary_tools_have_bounded_deadline(self):
        for name, result in [('telegram_sendMessage', {'ok': True, 'result': {'message_id': 7}}), ('telegram_download_file', {'ok': True, 'path': '/generated/file'}), ('read_event', {'id': 'evt_1', 'stream': 'chat'})]:
            with self.subTest(name=name):
                self.assertNotIn('isError', self.invoke(name, result))

    def test_transport_failure_is_not_retried_for_mutating_tool(self):
        with patch.dict(os.environ, {'AGENT_EVENTS_URL': 'http://generated', 'AGENT_EVENTS_TOKEN': 'generated'}), patch.object(mcp, 'call', side_effect=OSError('generated disconnect')) as call:
            reply = mcp.respond({'method': 'tools/call', 'params': {'name': 'telegram_sendMessage', 'arguments': {}}})
        self.assertTrue(reply['isError'])
        self.assertEqual(call.call_count, 1)

    def test_discovery_describes_already_granted_tools(self):
        description = telegram_api.DISCOVERY['function']['description']
        self.assertIn('already callable', description)
        self.assertNotIn('become callable', description)
