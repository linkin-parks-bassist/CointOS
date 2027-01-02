"""Fast unit tests for interactive OpenCode external session registration and CointOS MCP."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from datetime import datetime
import unittest
import pytest

from cointos import chat, external_sessions, opencode_mcp, service, storage as dbs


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

    def test_external_session_reply_tool_sends_and_marks_handled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'url': 'http://127.0.0.1:4222', 'token': 'admin-tok', 'config': {}}
            reg = external_sessions.register(svc, {'id': 'ses_reply', 'directory': tmp, 'locality': 'hosted'},
                                            lambda s, i: 'tok')
            with dbs.transaction(root) as db:
                for sid in ('agent.messages', 'user.messages'):
                    dbs.put(db, 'streams', sid, {'id': sid})
                dbs.put(db, 'identities', 'other_agent', {'id': 'other_agent', 'state': 'active', 'definition': {}})
                chat.ensure_mailbox(db)
            with dbs.connect(root) as db:
                actor = dbs.require(db, 'actors', reg['id'])

            async def run():
                catalog = await service.tool(svc, actor, 'catalog', {})
                self.assertIn('reply', [t['name'] for t in catalog])
                inbound = service.publish(svc, {
                    'stream': 'agent.messages', 'type': 'message.sent',
                    'payload': {'to': reg['id'], 'text': 'Hello session', 'reply_via': chat.ADDRESS},
                }, chat.ADDRESS)
                result = await service.tool(svc, actor, 'reply', {
                    'message_ids': [inbound['id']], 'text': 'Hello back',
                })
                self.assertTrue(result['ok'])
                self.assertEqual(result['to'], chat.ADDRESS)
                self.assertEqual(result['handled'], [inbound['id']])
                history = chat.history(root, reg['id'], 0)
                self.assertEqual([m['text'] for m in history], ['Hello session', 'Hello back'])
                self.assertTrue(history[0]['handled'])
                self.assertEqual(history[1]['reply_to'], inbound['id'])

                # Direct send_message with reply_to also marks the user message handled.
                second = service.publish(svc, {
                    'stream': 'agent.messages', 'type': 'message.sent',
                    'payload': {'to': reg['id'], 'text': 'Another question', 'reply_via': chat.ADDRESS},
                }, chat.ADDRESS)
                await service.tool(svc, actor, 'send_message', {
                    'to': chat.ADDRESS, 'text': 'Direct reply', 'reply_to': second['id'],
                })
                history = chat.history(root, reg['id'], 0)
                self.assertTrue(history[2]['handled'])
                self.assertEqual(history[3]['reply_to'], second['id'])

                # Reply to an agent message routes to that agent, not user chat.
                from_agent = service.publish(svc, {
                    'stream': 'agent.messages', 'type': 'message.sent',
                    'payload': {'to': reg['id'], 'text': 'Ping from agent'},
                }, 'other_agent')
                routed = await service.tool(svc, actor, 'reply', {
                    'message_ids': [from_agent['id']], 'text': 'Pong',
                })
                self.assertEqual(routed['to'], 'other_agent')
                self.assertEqual(routed['handled'], [from_agent['id']])

            asyncio.run(run())

    def test_external_session_full_catalog_and_shared_handlers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'url': 'http://127.0.0.1:4222', 'token': 'admin-tok', 'config': {}}
            reg = external_sessions.register(svc, {'id': 'ses_full', 'directory': tmp, 'locality': 'hosted'},
                                            lambda s, i: 'tok')
            with dbs.transaction(root) as db:
                for sid in ('agent.messages', 'user.messages'):
                    dbs.put(db, 'streams', sid, {'id': sid})
                chat.ensure_mailbox(db)
            with dbs.connect(root) as db:
                actor = dbs.require(db, 'actors', reg['id'])
            key = 'a' * 32
            data = b'%PDF-1.4\nfixture'
            attachment_dir = root / 'chat-attachments'
            attachment_dir.mkdir(mode=0o700)
            (attachment_dir / key).write_bytes(data)
            info = {'id': key, 'name': 'note.pdf', 'url': chat.ATTACHMENTS + key, 'size': len(data),
                    'sha256': hashlib.sha256(data).hexdigest(), 'mime': 'application/pdf'}

            async def run():
                from cointos import mcp
                catalog = await service.tool(svc, actor, 'catalog', {})
                self.assertEqual([t['name'] for t in catalog], [t['name'] for t in mcp.TOOLS])
                inbound = service.publish(svc, {
                    'stream': 'agent.messages', 'type': 'message.sent',
                    'payload': {'to': reg['id'], 'text': 'See attached', 'reply_via': chat.ADDRESS,
                                'attachments': [info]},
                }, chat.ADDRESS)
                with dbs.transaction(root) as db:
                    dbs.put(db, 'chat_attachment', key, {
                        'info': info, 'owner': chat.ADDRESS, 'scope': reg['id'], 'thread': reg['id'],
                        'created': 0.0, 'events': [inbound['id']],
                    })
                destination = Path(tmp) / 'out.pdf'
                result = await service.tool(svc, actor, 'read_attachment', {
                    'id': key, 'event_id': inbound['id'], 'destination': str(destination),
                })
                self.assertEqual(result, info)
                self.assertEqual(destination.read_bytes(), data)

                route = await service.tool(svc, actor, 'attachment_route', {
                    'id': 'r1', 'destination': str(Path(tmp) / 'incoming'),
                })
                self.assertEqual(route['id'], 'r1')
                status = await service.tool(svc, actor, 'attachment_status', {'detail': True})
                self.assertEqual([rule['id'] for rule in status['rules']], ['r1'])
                self.assertEqual(status['rules'][0]['identity'], reg['id'])

                first = await service.tool(svc, actor, 'report_result', {
                    'location': 'x', 'milestone': 'm1', 'summary': 's',
                })
                again = await service.tool(svc, actor, 'report_result', {'location': 'x', 'milestone': 'm1'})
                self.assertFalse(first['duplicate'])
                self.assertTrue(again['duplicate'])
                self.assertEqual(await service.tool(svc, actor, 'obligations', {}), [])

                for name, body, pattern in [
                    ('refresh_context', {'handoff': 'x'}, 'unavailable for an interactive harness session'),
                    ('reset_context', {}, 'unavailable for an interactive harness session'),
                    ('complete_job', {'result': 'done'}, 'unavailable for an interactive harness session'),
                    ('schedules', {}, 'persistent schedules require a persistent identity'),
                    ('create_station', {'id': 's', 'directory': tmp}, 'requires a persistent identity'),
                    ('report_evaluation', {'outcome': 'indeterminate'}, 'assigned evaluation job'),
                    ('set_priority', {'priority': 5}, 'no scheduler instance priority'),
                ]:
                    with self.assertRaisesRegex(ValueError, pattern):
                        await service.tool(svc, actor, name, body)

            asyncio.run(run())

    def test_external_resource_workflow_uses_session_owner_and_native_filesystem(self):
        for client in ('opencode', 'codex'):
            with self.subTest(client=client), tempfile.TemporaryDirectory() as tmp:
                root = dbs.initialize(Path(tmp) / 'state')
                watched = Path(tmp) / 'watched'
                watched.mkdir()
                protected = Path(tmp) / 'protected'
                protected.mkdir()
                svc = {'root': root, 'url': 'http://localhost', 'source_locks': {},
                       'config': {'protected_roots': [{'path': str(protected), 'allowed_identity': 'private'}]}}
                # Use the real registration shape, including its synthetic parent.
                reg = external_sessions.register(svc, {'id': 'resource-test', 'client': client,
                    'directory': tmp, 'locality': 'hosted'}, lambda *_: 'token')
                sibling = external_sessions.register(svc, {'id': 'sibling', 'client': client,
                    'directory': tmp}, lambda *_: 'sibling-token')
                with dbs.connect(root) as db:
                    actor = dbs.require(db, 'actors', reg['id'])
                    other = dbs.require(db, 'actors', sibling['id'])
                self.assertIn('configure_source', reg['notice'])
                self.assertIn('create_stream', (Path(reg['knowledge_tree']) / 'where/am/i.md').read_text())

                async def run():
                    from cointos import mcp
                    catalog = await service.tool(svc, actor, 'catalog', {})
                    schemas = {item['name']: item for item in mcp.TOOLS}
                    for name in ('create_stream', 'configure_source', 'remove_source', 'list_sources'):
                        self.assertEqual(next(item for item in catalog if item['name'] == name), schemas[name])
                    info = await service.tool(svc, actor, 'session_info', {})
                    self.assertIn('how/do/agents/create/event/streams.md', info['event_resources'])
                    await service.tool(svc, actor, 'create_stream', {'id': 'observations'})
                    await service.tool(svc, actor, 'configure_source', {'id': 'watch', 'kind': 'filesystem',
                        'stream': 'observations', 'path': 'watched', 'glob': '*.txt'})
                    await service.tool(svc, actor, 'subscribe_events', {'streams': ['observations']})
                    with dbs.connect(root) as db:
                        self.assertIsNone(dbs.get(db, 'identities', '__interactive__'))
                        source = dbs.require(db, 'sources', 'watch')
                        self.assertEqual(source['owner'], reg['id'])
                        self.assertEqual(dbs.require(db, 'streams', 'observations')['owner'], reg['id'])
                    (watched / 'new.txt').write_text('new observation')
                    await service.poll_source(svc, source)
                    inbox = await service.tool(svc, actor, 'inbox', {})
                    self.assertTrue(any(event['stream'] == 'observations' for event in inbox))
                    self.assertEqual(len(await service.tool(svc, actor, 'list_sources', {})), 1)
                    self.assertEqual(await service.tool(svc, other, 'list_sources', {}), [])
                    for name, args in [('create_stream', {'id': 'observations'}),
                                       ('remove_source', {'id': 'watch'}),
                                       ('configure_source', {'id': 'watch', 'kind': 'filesystem',
                                        'stream': 'observations', 'path': 'watched'})]:
                        with self.assertRaisesRegex(ValueError, 'not owned'):
                            await service.tool(svc, other, name, args)
                    with self.assertRaisesRegex(ValueError, 'protected root'):
                        await service.tool(svc, actor, 'configure_source', {'id': 'denied',
                            'kind': 'filesystem', 'stream': 'observations', 'path': str(protected)})
                    external_sessions.disconnect(svc, reg['id'])
                    with self.assertRaisesRegex(ValueError, 'inactive'):
                        await service.tool(svc, actor, 'remove_source', {'id': 'watch'})
                    external_sessions.register(svc, {'id': 'resource-test', 'client': client,
                        'directory': tmp}, lambda *_: 'token')
                    self.assertEqual(len(await service.tool(svc, actor, 'list_sources', {})), 1)
                    await service.tool(svc, actor, 'remove_source', {'id': 'watch'})
                    self.assertFalse((await service.tool(svc, actor, 'list_sources', {}))[0]['enabled'])
                asyncio.run(run())

    def test_install_into_opencode_preserves_existing_servers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'opencode.json'
            cfg.write_text(json.dumps({'mcp': {'servers': {'knowledgetrees': {'type': 'local'}}}}))
            opencode_mcp.install_into_opencode(cfg)
            updated = json.loads(cfg.read_text())
            self.assertIn('knowledgetrees', updated['mcp']['servers'])
            self.assertIn('cointos', updated['mcp']['servers'])
            self.assertEqual(updated['mcp']['servers']['cointos']['command'][-2:], ['-m', 'cointos.opencode_mcp'])

    def test_external_session_inbox_does_not_steal_sibling_explicit_session_lifecycle_events(self):
        from aiohttp.test_utils import TestClient, TestServer
        from cointos import job_lifecycle

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = dbs.initialize(Path(tmp) / 'state')
                tok_file = Path(tmp) / 'sched_token'
                tok_file.write_text('dummy-token')
                app = service.application(root, {
                    'scheduler_url': 'http://127.0.0.1:1',
                    'scheduler_token_file': str(tok_file),
                    'poll_seconds': 999,
                }, 'http://127.0.0.1:4222')
                svc = app['service']
                server_pid = 424242
                sess_a = external_sessions.register(svc, {
                    'id': 'ses_alpha', 'client': 'opencode', 'directory': tmp,
                    'locality': 'hosted', 'pid': server_pid,
                }, lambda *_: 'tok_a')
                sess_b = external_sessions.register(svc, {
                    'id': 'ses_beta', 'client': 'opencode', 'directory': tmp,
                    'locality': 'hosted', 'pid': server_pid + 1, 'ppid': server_pid,
                }, lambda *_: 'tok_b')
                with dbs.transaction(root) as db:
                    child = {
                        'id': 'event_child_of_beta',
                        'origin': 'event_child_of_beta',
                        'parent': '__interactive__',
                        'parent_job': sess_b['id'],
                        'state': 'failed',
                    }
                    dbs.put(db, 'ephemera', child['id'], child)
                    job_lifecycle.publish(db, child, 'failed', service.publish_tx, {'reason': 'boom'})

                async with TestClient(TestServer(app)) as client:
                    headers = {'Authorization': 'Bearer ' + svc['token']}
                    resp_a = await client.get(f"/external_sessions/{sess_a['id']}/inbox?after=0", headers=headers)
                    self.assertEqual(resp_a.status, 200)
                    events_a = await resp_a.json()
                    self.assertEqual(events_a, [], 'Session A must not receive Session B child lifecycle events')

                    resp_b = await client.get(f"/external_sessions/{sess_b['id']}/inbox?after=0", headers=headers)
                    self.assertEqual(resp_b.status, 200)
                    events_b = await resp_b.json()
                    self.assertEqual(len(events_b), 1)
                    self.assertEqual(events_b[0]['type'], 'ephemeral.failed')
                    self.assertEqual(events_b[0]['payload']['job'], 'event_child_of_beta')
                    feed = await client.get(f"/external_sessions/{sess_b['id']}/inbox?follow=1&brief=1",
                                            headers=headers)
                    frame = await asyncio.wait_for(feed.content.readuntil(b'\n\n'), 2)
                    rendered = json.loads(frame.split(b'data: ')[1])
                    self.assertIn('Job failed', rendered.pop('brief'))
                    self.assertIs(rendered.pop('preempt'), True)
                    self.assertEqual(rendered, events_b[0])
                    path = '/streams/' + rendered['stream']
                    bad = await client.patch(path, headers=headers, json={'preempt': 'false'})
                    self.assertEqual(bad.status, 400)
                    for revision, flag in enumerate((False, True), 1):
                        changed = await client.patch(path, headers=headers, json={'preempt': flag})
                        self.assertEqual(changed.status, 200)
                        with dbs.transaction(root) as db:
                            job_lifecycle.publish(db, child, 'failed', service.publish_tx,
                                                  {'runtime_revision': revision})
                        service._notify_event(svc)
                        frame = await asyncio.wait_for(feed.content.readuntil(b'\n\n'), 2)
                        self.assertIs(json.loads(frame.split(b'data: ')[1])['preempt'], flag)
                    feed.close()
                # A cancelled background tick can still have a SQLite writer
                # in the executor. Drain it before removing the database.
                await asyncio.get_running_loop().shutdown_default_executor()

        asyncio.run(run())


    def test_provider_aware_disclosure_allows_copilot_for_work_but_blocks_personal(self):
        from cointos import disclosure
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
        from cointos import spawning
        backends = {
            'local': {'mode': 'step', 'location': 'local', 'model': 'QFN'},
            'github-copilot/gemini-4-neon': {'mode': 'opencode', 'location': 'hosted', 'provider': 'github-copilot', 'model': 'gemini-4-neon'},
            'opencode-go/deepseek-v4.1-flash': {'mode': 'opencode', 'location': 'hosted', 'provider': 'opencode-go', 'model': 'deepseek-v4.1-flash'},
        }
        prof_station = {'id': 'work', 'directory': str(Path.home() / 'Work'), 'local_only': True, 'allowed_providers': ['local', 'github-copilot']}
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

    def test_interactive_session_event_subscriptions_and_disclosure(self):
        import asyncio
        from cointos import service
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'config': {'poll_seconds': 1.0}, 'url': 'http://127.0.0.1:4222'}
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'work.outlook.inbox', {'id': 'work.outlook.inbox', 'allowed_providers': ['local', 'github-copilot']})
                dbs.put(db, 'streams', 'personal.secret', {'id': 'personal.secret', 'allowed_providers': ['local']})
                dbs.put(db, 'ephemera', 'opencode_ses_test1', {
                    'id': 'opencode_ses_test1', 'parent': '__interactive__', 'driver': 'external', 'state': 'active',
                    'backend_location': 'hosted', 'provider': 'github-copilot', 'directory': tmp,
                })
            actor = {'identity': '__interactive__', 'ephemeral': True, 'external': True,
                     'execution': 'opencode_ses_test1', 'locality': 'hosted',
                     'provider': 'github-copilot', 'directory': tmp}

            # 1. Subscribing to personal.secret (local-only) is refused for hosted Copilot session
            with self.assertRaises(ValueError):
                asyncio.run(service.tool(svc, actor, 'subscribe_events', {'streams': ['personal.secret']}))

            # 2. Subscribing to work.outlook.inbox succeeds and appears in list_subscriptions
            res = asyncio.run(service.tool(svc, actor, 'subscribe_events', {'streams': ['work.outlook.inbox'], 'type': 'email.received'}))
            self.assertEqual(len(res['subscriptions']), 1)
            subs = asyncio.run(service.tool(svc, actor, 'list_subscriptions', {}))
            self.assertEqual(len(subs), 1)
            self.assertEqual(subs[0]['stream'], 'work.outlook.inbox')

            # 3. Publishing an event delivers to interactive inbox and creates ZERO deliveries rows
            ev = service.publish(svc, {'stream': 'work.outlook.inbox', 'type': 'email.received', 'payload': {'subject': 'Hello'}})
            with dbs.transaction(root) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0], 0)
            inbox = asyncio.run(service.tool(svc, actor, 'inbox', {'after': 0}))
            self.assertEqual([e['id'] for e in inbox], [ev['id']])

            # 4. Unsubscribing stops matching future inbox reads
            asyncio.run(service.tool(svc, actor, 'unsubscribe_events', {'streams': ['work.outlook.inbox']}))
            inbox_after = asyncio.run(service.tool(svc, actor, 'inbox', {'after': 0}))
            self.assertEqual(inbox_after, [])

    def test_inbox_plugin_uses_session_prompt_not_synthetic(self):
        plugin_path = Path(__file__).resolve().parents[2] / 'cointos/opencode_inbox_plugin.mjs'
        src = plugin_path.read_text()
        self.assertIn('ctx.session.prompt(', src)
        self.assertNotIn('ctx.session.synthetic(', src)
        self.assertIn('formatEventPrompt(', src)

    @pytest.mark.slow
    def test_inbox_plugin_delivers_events_via_session_prompt_like_ephemera(self):
        self.check_plugin_delivery(False)

    @pytest.mark.slow
    def test_inbox_before_first_typed_prompt(self):
        self.check_plugin_delivery(True)

    def check_plugin_delivery(self, initial):
        import os
        import shutil
        import subprocess
        plugin_path = Path(__file__).resolve().parents[2] / 'cointos/opencode_inbox_plugin.mjs'
        src = plugin_path.read_text()
        self.assertIn('ctx.session.prompt(', src)
        self.assertNotIn('ctx.session.synthetic(', src)
        node = shutil.which('node')
        if not node:
            self.skipTest('node not available')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'cointos'
            root.mkdir()
            (root / 'token').write_text('tok-test\n')
            harness = f"""
import plugin from {json.dumps(plugin_path.as_uri())};
const prompts = [];
const synthetics = [];
const hooks = {{}};
const ev = {{
  id: 'evt_abc123',
  preempt: false,
  seq: 42,
  at: 1796970000,
  stream: 'agent.messages',
  type: 'message.sent',
  publisher: 'cointos-maintainer',
  payload: {{ text: 'Hello interactive session' }},
}};
let sent = false;
let doneResolve;
const delivered = new Promise(r => {{ doneResolve = r; }});
globalThis.fetch = async (url, opts) => {{
  if (String(url).endsWith('/external_sessions')) {{
    return new Response(JSON.stringify({{ id: 'opencode_ses_test', token: 'sess-tok' }}), {{ status: 200 }});
  }}
  if (String(url).includes('/inbox?follow=1')) {{
    const stream = new ReadableStream({{
      start(controller) {{
        if (!sent) {{
          sent = true;
          controller.enqueue(new TextEncoder().encode(`id: 42\\ndata: ${{JSON.stringify(ev)}}\\n\\n`));
        }}
        controller.close();
      }},
    }});
    return new Response(stream, {{ status: 200 }});
  }}
  return new Response('[]', {{ status: 200 }});
}};
const ctx = {{
  location: {{ directory: {json.dumps(tmp)} }},
  session: {{
    hook: async (name, fn) => {{ hooks[name] = fn; }},
    prompt: async (arg) => {{ prompts.push(arg); doneResolve(); }},
    synthetic: async (arg) => {{ synthetics.push(arg); }},
  }},
}};
process.env.COINTOS_OPENCODE_TUI = {str(initial).lower()} ? String(process.ppid) : 'wrong-parent';
process.env.COINTOS_OPENCODE_SESSION = 'ses_test';
await plugin.setup(ctx);
if (!{str(initial).lower()}) hooks.prompt({{ sessionID: 'ses_test' }});
await delivered;
for (const entry of globalThis.__cointosInboxWatched.values()) entry.abort.abort();
console.log(JSON.stringify({{ prompts, synthetics }}));
"""
            env = {**os.environ, 'COINTOS_ROOT': str(root), 'COINTOS_URL': 'http://127.0.0.1:4222'}
            proc = subprocess.run([node, '--input-type=module', '-e', harness], env=env, capture_output=True, text=True, check=True)
            out = json.loads(proc.stdout)
            self.assertEqual(out['synthetics'], [])
            self.assertEqual(len(out['prompts']), 1)
            p = out['prompts'][0]
            self.assertEqual(p['sessionID'], 'ses_test')
            self.assertEqual(p['delivery'], 'steer')
            self.assertTrue(p['resume'])
            self.assertNotIn('id', p)
            self.assertIn(f'[#42 {datetime.fromtimestamp(1796970000).astimezone().isoformat()} ', p['text'])
            self.assertIn('agent.messages message.sent @cointos-maintainer]', p['text'])
            self.assertIn('Hello interactive session', p['text'])
            event_file = root / 'ephemera/opencode_ses_test/events/evt_abc123.json'
            self.assertTrue(event_file.is_file())
            self.assertNotIn('preempt', json.loads(event_file.read_text()))
            self.assertNotIn(str(event_file), p['text'])
            self.assertNotIn('Context prepared at: ', p['text'])


if __name__ == '__main__':
    unittest.main()
