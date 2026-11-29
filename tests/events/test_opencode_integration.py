"""Fast unit tests for interactive OpenCode external session registration and CointOS MCP."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from agent_events import external_sessions, opencode_mcp, service, storage as dbs


class OpenCodeIntegrationTests(unittest.TestCase):
    def test_register_temp_knowledge_and_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'url': 'http://127.0.0.1:4222', 'token': 'admin-tok', 'config': {}}
            reg = external_sessions.register(svc, {
                'id': 'ses_demo123', 'directory': tmp, 'locality': 'hosted', 'title': 'Demo OpenCode',
            }, lambda s, ident: 'tok-' + ident)
            self.assertEqual(reg['id'], 'opencode_ses_demo123')
            self.assertTrue(reg['temporary'])
            kt_where = Path(reg['knowledge_tree']) / 'where/am/i.md'
            self.assertTrue(kt_where.is_file())
            self.assertIn('temporary interactive OpenCode session', kt_where.read_text())
            self.assertEqual(len(external_sessions.list_active(root)), 1)

            disc = external_sessions.disconnect(svc, reg['id'])
            self.assertTrue(disc['disconnected'])
            self.assertEqual(external_sessions.list_active(root), [])

    def test_external_actor_tools_and_sandbox_visibility_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'normal', {'id': 'normal', 'directory': tmp})
                dbs.put(db, 'stations', 'sealed', {'id': 'sealed', 'directory': tmp, 'sandbox': {'mode': 'bwrap-airgap'}})
                dbs.put(db, 'identities', 'cointelamateur', {'id': 'cointelamateur', 'state': 'active', 'station': 'normal'})
                dbs.put(db, 'identities', 'extbot', {'id': 'extbot', 'state': 'active', 'station': 'sealed'})
                dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
            svc = {'root': root, 'url': 'http://127.0.0.1:4222', 'token': 'admin-tok', 'config': {}}
            reg = external_sessions.register(svc, {'id': 'ses_test', 'directory': tmp, 'locality': 'hosted'}, lambda s, i: 'tok')
            with dbs.connect(root) as db:
                actor = dbs.require(db, 'actors', reg['id'])

            async def run_tools():
                catalog = await service.tool(svc, actor, 'catalog', {})
                names = [t['name'] for t in catalog]
                self.assertIn('session_info', names)
                self.assertIn('spawn_ephemeral', names)
                info = await service.tool(svc, actor, 'session_info', {})
                self.assertEqual(info['id'], reg['id'])
                self.assertTrue(info['temporary'])

                peers = await service.tool(svc, actor, 'list_identities', {})
                ident_ids = [i['id'] for i in peers['identities']]
                self.assertIn('cointelamateur', ident_ids)
                self.assertNotIn('extbot', ident_ids)  # sandboxed agent stays invisible

                sent = await service.tool(svc, actor, 'send_message', {'to': 'cointelamateur', 'text': 'hello'})
                self.assertTrue(sent['accepted'])

                with self.assertRaisesRegex(ValueError, 'recipient is unavailable'):
                    await service.tool(svc, actor, 'send_message', {'to': 'extbot', 'text': 'hello'})

            asyncio.run(run_tools())

    def test_install_into_opencode_preserves_existing_servers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'opencode.json'
            cfg.write_text(json.dumps({'mcp': {'servers': {'knowledgetrees': {'type': 'local'}}}}))
            opencode_mcp.install_into_opencode(cfg)
            updated = json.loads(cfg.read_text())
            self.assertIn('knowledgetrees', updated['mcp']['servers'])
            self.assertIn('cointos', updated['mcp']['servers'])
            self.assertEqual(updated['mcp']['servers']['cointos']['command'][-2:], ['-m', 'agent_events.opencode_mcp'])


    def test_provider_aware_disclosure_allows_copilot_for_work_but_blocks_personal(self):
        from agent_events import disclosure
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'work', {'id': 'work', 'directory': tmp, 'local_only': False, 'allowed_providers': ['local', 'github-copilot']})
                dbs.put(db, 'stations', 'personal', {'id': 'personal', 'directory': tmp, 'local_only': True})
                dbs.put(db, 'identities', 'cointelprofessional', {'id': 'cointelprofessional', 'state': 'active', 'station': 'work', 'allowed_providers': ['local', 'github-copilot']})
                dbs.put(db, 'identities', 'cointelpersonal', {'id': 'cointelpersonal', 'state': 'active', 'station': 'personal', 'local_only': True})
                work_ev = {'id': 'e_work', 'stream': 'agent.messages', 'publisher': 'cointelprofessional'}
                pers_ev = {'id': 'e_pers', 'stream': 'agent.messages', 'publisher': 'cointelpersonal'}
                self.assertTrue(disclosure.readable(db, work_ev, 'hosted', 'github-copilot'))
                self.assertFalse(disclosure.readable(db, work_ev, 'hosted', 'opencode-go'))
                self.assertTrue(disclosure.readable(db, work_ev, 'local', 'local'))
                self.assertFalse(disclosure.readable(db, pers_ev, 'hosted', 'github-copilot'))
                self.assertTrue(disclosure.readable(db, pers_ev, 'local', 'local'))

    def test_spawning_honours_allowed_providers_while_blocking_unlisted_and_personal(self):
        from agent_events import spawning
        backends = {
            'local': {'mode': 'step', 'location': 'local', 'model': 'QFN'},
            'github-copilot/gemini-4-neon': {'mode': 'opencode', 'location': 'hosted', 'provider': 'github-copilot', 'model': 'gemini-4-neon'},
            'opencode-go/deepseek-v4.1-flash': {'mode': 'opencode', 'location': 'hosted', 'provider': 'opencode-go', 'model': 'deepseek-v4.1-flash'},
        }
        prof_station = {'id': 'work', 'directory': '/tmp', 'local_only': True, 'allowed_providers': ['local', 'github-copilot']}
        pers_station = {'id': 'pers', 'directory': '/tmp', 'local_only': True}
        prof = {'id': 'cointelprofessional', 'station': 'work', 'backend': 'local', 'local_only': True,
                'allowed_providers': ['local', 'github-copilot'], 'definition': {}}
        pers = {'id': 'cointelpersonal', 'station': 'pers', 'backend': 'local', 'local_only': True, 'definition': {}}

        # public_backends exposes github-copilot/* to cointelprofessional but hides opencode-go/*
        pro_visible = [b['id'] for b in spawning.public_backends(
            backends, local_only=True, allowed_providers=spawning.effective_allowed_providers(prof_station, prof))]
        self.assertIn('local', pro_visible)
        self.assertIn('github-copilot/gemini-4-neon', pro_visible)
        self.assertNotIn('opencode-go/deepseek-v4.1-flash', pro_visible)

        # resolve allows cointelprofessional -> github-copilot/gemini-4-neon, blocks opencode-go and cointelpersonal -> hosted
        resolved = spawning.resolve({}, prof, {'work': prof_station}, backends, backend='github-copilot/gemini-4-neon')
        self.assertEqual(resolved['backend'], 'github-copilot/gemini-4-neon')
        with self.assertRaises(ValueError):
            spawning.resolve({}, prof, {'work': prof_station}, backends, backend='opencode-go/deepseek-v4.1-flash')
        with self.assertRaises(ValueError):
            spawning.resolve({}, pers, {'pers': pers_station}, backends, backend='github-copilot/gemini-4-neon')


if __name__ == '__main__':
    unittest.main()
