"""Codex shares OpenCode's tool contract while retaining its own identity and provider."""
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from cointos import external_sessions, interactive_mcp, service, storage as dbs


class CodexIntegrationTests(unittest.TestCase):
    def test_codex_launcher_registers_thread_as_openai_hosted(self):
        with mock.patch.dict(os.environ, {'CODEX_THREAD_ID': 'thread-demo', 'OPENCODE_SESSION_ID': 'ses_other'}, clear=True), \
             mock.patch.object(interactive_mcp, '_events_endpoint', return_value=('http://events', 'admin')), \
             mock.patch.object(interactive_mcp, 'call', return_value={'id': 'codex_thread-demo'}) as request:
            registration, _, _ = interactive_mcp.register_session(client='codex')
        body = request.call_args.args[3]
        self.assertEqual(body['id'], 'thread-demo')
        self.assertEqual((body['client'], body['locality'], body['provider']), ('codex', 'hosted', 'openai'))
        self.assertEqual(registration['id'], 'codex_thread-demo')

    def test_shared_catalog_bidirectional_messages_and_disclosure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'url': 'http://events', 'token': 'admin', 'config': {}}
            opencode = external_sessions.register(svc, {
                'id': 'ses_demo', 'client': 'opencode', 'directory': tmp, 'pid': os.getpid(),
            }, lambda s, i: 'test-token')
            codex = external_sessions.register(svc, {
                'id': 'interactive_demo', 'client': 'codex', 'directory': tmp,
                'pid': os.getpid(), 'ppid': os.getpid(),
            }, lambda s, i: 'test-token')
            # A Codex MCP sharing an OS parent must never adopt OpenCode's session.
            self.assertTrue(codex['id'].startswith('codex_'))
            self.assertNotEqual(codex['id'], opencode['id'])
            self.assertIn('Codex session', (Path(codex['knowledge_tree'])/'where/am/i.md').read_text())
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
                actors = [dbs.require(db, 'actors', r['id']) for r in (opencode, codex)]
                dbs.put(db, 'event_labels', 'private-marker', {'local_only': True})
            async def check():
                oc_catalog = await service.tool(svc, actors[0], 'catalog', {})
                cx_catalog = await service.tool(svc, actors[1], 'catalog', {})
                self.assertEqual(cx_catalog, oc_catalog)
                self.assertEqual({t['name'] for t in cx_catalog}, {
                    'session_info', 'list_identities', 'list_backends', 'get_provider_usage', 'list_streams',
                    'create_stream', 'configure_source', 'remove_source', 'list_sources',
                    'send_message', 'inbox', 'emit_event', 'ack_event', 'read_event', 'spawn_ephemeral',
                    'subscribe_events', 'unsubscribe_events', 'list_subscriptions',
                    'list_ephemera', 'ephemeral_status', 'control_ephemeral', 'read_transcript',
                })
                for sender, target in ((actors[1], opencode), (actors[0], codex)):
                    sent = await service.tool(svc, sender, 'send_message', {'to': target['id'], 'text': 'generated fixture'})
                    self.assertTrue(sent['accepted'])
                for actor in actors:
                    inbox = await service.tool(svc, actor, 'inbox', {})
                    self.assertEqual(len(inbox), 1)
                    self.assertEqual(inbox[0]['payload']['text'], 'generated fixture')
                info = await service.tool(svc, actors[1], 'session_info', {})
                self.assertEqual(info['provider'], 'openai')
                from cointos import disclosure
                with dbs.connect(root) as db:
                    event = {'id': 'private-marker', 'stream': 'agent.messages', 'publisher': 'fixture'}
                    self.assertFalse(disclosure.readable(db, event, 'hosted', info['provider']))
            asyncio.run(check())
            external_sessions.disconnect(svc, codex['id'])
            with dbs.connect(root) as db:
                self.assertEqual(dbs.require(db, 'ephemera', codex['id'])['state'], 'complete')
                self.assertEqual(dbs.require(db, 'ephemera', opencode['id'])['state'], 'active')


if __name__ == '__main__':
    unittest.main()
