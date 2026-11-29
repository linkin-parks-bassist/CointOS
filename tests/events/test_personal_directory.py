"""Generated proof that an identity can own a personal folder outside its station cwd."""
import contextlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_events import context, knowledge, service, storage as dbs


FAKE_KT_SCRIPT = r"""#!__PYTHON__
import json
import os
import sys
from pathlib import Path

root = Path.cwd() / '.knowledge'


def address(value):
    scope, separator, relative = value.partition(':')
    if not separator:
        scope, relative = 'local', value
    if scope == 'local':
        return root / relative
    if scope == 'global':
        return Path(os.environ.get('KT_GLOBAL_ROOT', '/nonexistent')) / relative
    roots = json.loads(Path(os.environ['KT_CONFIG']).read_text()).get('roots', {})
    for name, spec in roots.items():
        if scope in (name, spec['path']):
            return Path(spec['path']) / relative
    raise SystemExit('unknown scope: ' + value)


def read(value):
    path = address(value)
    source = path.read_text(encoding='utf-8')
    return {'address': value, 'revision': 'rev_generated', 'source': source,
            'rendered': source, 'inlines': []}


args = sys.argv[1:]
if not args:
    raise SystemExit('no command')
command = args[0]
if command == 'init':
    (root / 'where/am').mkdir(parents=True, exist_ok=True)
    (root / 'where/am/i.md').write_text(args[1], encoding='utf-8')
elif command == 'info':
    print('=== local:where/am/i.md ===')
    print(read('local:where/am/i.md')['rendered'])
elif command == 'open':
    print(json.dumps(read(args[-1])))
elif command == 'add':
    index = args.index('--')
    question, answer = args[index + 1], args[index + 2]
    path = root / ('/'.join(question.lower().split()) + '.md')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(answer, encoding='utf-8')
elif command == 'rewrite':
    index = args.index('--')
    address(args[index + 1]).write_text(args[index + 3], encoding='utf-8')
elif command == '--lean':
    print('')
else:
    raise SystemExit('unsupported command: ' + command)
"""


def write_script(directory):
    path = Path(directory) / 'fake-kt'
    path.write_text(FAKE_KT_SCRIPT.replace('__PYTHON__', sys.executable), encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


class Runtime:
    """Minimal runtime contract used by creation, knowledge/event reads and rebind."""

    def __init__(self):
        self.calls = []

    async def __call__(self, state, action, body=None):
        self.calls.append((action, body))
        if action == 'capabilities':
            return {'execution_protocol': 2, 'input_modes': ['inject', 'queue'],
                    'execution_status_versions': [1], 'control_protocol': 1}
        if action == 'backends':
            return {'local': {'location': 'local'}}
        if action == 'instances':
            return body
        if action.startswith('instances/') and action.endswith('/status'):
            ident = action.split('/')[1]
            return {'phase': 'idle', 'revision': 1, 'requests': [],
                    'instance': {'id': ident, 'state': 'idle'}}
        if action.startswith('instances/') and action.endswith('/control'):
            ident = action.split('/')[1]
            phase = 'stopped' if body['action'] == 'stop' else 'idle'
            return {'status': {'phase': phase, 'revision': 2, 'requests': [],
                               'instance': {'id': ident, 'state': phase}}}
        if action.startswith('instances/') and action.endswith('/binding'):
            ident = action.split('/')[1]
            return {'id': ident, 'backend': body['backend']}
        raise AssertionError('unexpected runtime path: ' + action)


class PersonalDirectory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='generated-personal-directory-')
        base = Path(self.temp.name)
        self.root = dbs.initialize(base / 'events')
        self.station = base / 'station-cwd'
        self.station.mkdir()
        (self.station / 'station-owned.txt').write_text('station content\n', encoding='utf-8')
        self.personal = base / 'identity-memory'
        (self.personal / '.knowledge/where/am').mkdir(parents=True)
        self.persona = 'Custom persona kept by the personal tree.\n\nDurable memory marker.\n'
        (self.personal / '.knowledge/where/am/i.md').write_text(self.persona, encoding='utf-8')
        self.other_station = base / 'other-station'
        self.other_station.mkdir()
        self.global_tree = base / 'global'
        self.global_tree.mkdir()
        self.state = {'root': self.root, 'url': 'http://generated', 'token': 'generated',
                      'config': {'global_tree': str(self.global_tree)}, 'closing': False}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(self.station),
                                             'tools': [], 'knowledge': True})
            dbs.put(db, 'stations', 'other', {'id': 'other', 'directory': str(self.other_station),
                                              'tools': [], 'knowledge': True})
        self.script_dir = tempfile.TemporaryDirectory(prefix='generated-personal-kt-')
        self.env = patch.dict(os.environ, {'AGENT_EVENTS_KT': write_script(self.script_dir.name)})
        self.env.start()
        knowledge._STARTUP.clear()
        self.runtime = Runtime()
        self.runtime_patch = patch.object(service, 'runtime', self.runtime)
        self.runtime_patch.start()
        self.body = {'id': 'agent', 'station': 'desk', 'backend': 'local',
                     'context': 'Custom persona kept by the personal tree.',
                     'personal_directory': str(self.personal)}

    def tearDown(self):
        self.runtime_patch.stop()
        self.env.stop()
        knowledge._STARTUP.clear()
        self.script_dir.cleanup()
        self.temp.cleanup()

    def snapshot(self, folder):
        return {str(path.relative_to(folder)): path.read_text(encoding='utf-8')
                for path in sorted(Path(folder).rglob('*')) if path.is_file()}

    def get(self, kind, key):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return dbs.get(db, kind, key)

    def test_identity_directory_precedence_and_default_layout(self):
        explicit = context.identity_directory(
            self.root, {'id': 'agent', 'personal_directory': str(self.personal),
                        'private_tree': str(self.root / 'identities/agent/.knowledge')})
        self.assertEqual(explicit, self.personal.resolve())
        self.assertEqual(context.identity_knowledge(
            self.root, {'id': 'agent', 'personal_directory': str(self.personal),
                        'private_tree': str(self.root / 'identities/agent/.knowledge')}),
            self.personal.resolve() / '.knowledge')
        retained = context.identity_directory(
            self.root, {'id': 'agent', 'private_tree': str(self.personal / '.knowledge')})
        self.assertEqual(retained, self.personal.resolve())
        legacy = context.identity_directory(self.root, {'id': 'agent'})
        self.assertEqual(legacy, self.root / 'identities' / 'agent')
        from_definition = context.identity_directory(
            self.root, {'id': 'agent', 'definition': {'personal_directory': str(self.personal)}})
        self.assertEqual(from_definition, self.personal.resolve())

    async def test_creation_places_config_events_and_memory_in_personal_folder(self):
        station_before = self.snapshot(self.station)
        record = await service.identity_create(self.state, self.body)
        self.assertEqual(record['personal_directory'], str(self.personal.resolve()))
        self.assertEqual(Path(record['private_tree']), self.personal.resolve() / '.knowledge')
        self.assertTrue((self.personal / 'agent.json').is_file())
        self.assertIn('personal_directory', json.loads((self.personal / 'agent.json').read_text()))
        self.assertEqual((self.personal / '.knowledge/where/am/i.md').read_text(), self.persona)
        self.assertEqual(self.snapshot(self.station), station_before)
        self.assertFalse((self.station / 'agent.json').exists())
        self.assertFalse((self.station / '.knowledge').exists())
        self.assertFalse((self.station / 'events').exists())

        event = {'id': 'evt_personal', 'seq': 1, 'at': 1, 'stream': 'chat',
                 'type': 'message.received', 'publisher': 'user', 'payload': {'text': 'archive me'}}
        folder = context.identity_directory(self.root, record)
        context.packet(folder, record['definition'], [event], event,
                       self.state['config']['global_tree'])
        self.assertTrue((self.personal / 'events/evt_personal.json').is_file())
        self.assertTrue((self.personal / 'context/window.json').is_file())
        self.assertFalse((self.station / 'events').exists())
        self.assertFalse((self.station / 'context').exists())
        self.assertEqual(self.snapshot(self.station), station_before)

    async def test_knowledge_read_event_restart_and_rebind_use_personal_folder(self):
        record = await service.identity_create(self.state, self.body)
        actor = {'identity': record['id'], 'execution': record['instance'], 'ephemeral': False}
        knowledge_leaf = knowledge.read(context.identity_directory(self.root, record), 'local:where/am/i.md', self.state['config']['global_tree'])
        self.assertIn('Durable memory marker.', knowledge_leaf['source'])
        self.assertEqual(knowledge_leaf['address'], 'local:where/am/i.md')

        event = {'id': 'evt_manual', 'seq': 1, 'at': 1, 'stream': 'chat',
                 'type': 'message.received', 'publisher': 'user', 'payload': {'text': 'personal-only'}}
        (self.personal / 'events').mkdir()
        (self.personal / 'events/evt_manual.json').write_text(json.dumps(event), encoding='utf-8')
        self.assertEqual(await service.tool(self.state, actor, 'read_event', {'id': 'evt_manual'}), event)

        knowledge._STARTUP.clear()
        restarted = self.get('identities', 'agent')
        folder = context.identity_directory(self.root, restarted)
        self.assertEqual(folder, self.personal.resolve())
        config, startup = context.configuration(folder,
                                                self.state['config']['global_tree'])
        self.assertEqual(config['personal_directory'], str(self.personal.resolve()))
        self.assertIn('Durable memory marker.', startup)
        self.assertEqual((self.personal / '.knowledge/where/am/i.md').read_text(), self.persona)

        before = len(self.runtime.calls)
        replay = await service.identity_create(self.state, self.body)
        self.assertEqual(replay['instance'], record['instance'])
        self.assertEqual(Path(replay['private_tree']), self.personal.resolve() / '.knowledge')
        self.assertFalse(any(action == 'instances' for action, _ in self.runtime.calls[before:]))

        station_before = self.snapshot(self.station)
        rebound = await service.change_backend(self.state, 'agent',
            {'id': 'move-station', 'backend': 'local', 'station': 'other'})
        self.assertEqual(rebound['station'], 'other')
        moved_config = json.loads((self.personal / 'agent.json').read_text())
        self.assertEqual(moved_config['station'], 'other')
        self.assertEqual(moved_config['personal_directory'], str(self.personal.resolve()))
        self.assertEqual(Path(rebound['private_tree']), self.personal.resolve() / '.knowledge')
        self.assertEqual(self.snapshot(self.station), station_before)
        self.assertFalse((self.station / 'agent.json').exists())

    async def test_default_layout_stays_compatible_without_personal_directory(self):
        body = {'id': 'legacy', 'station': 'desk', 'backend': 'local', 'context': 'Legacy persona.'}
        record = await service.identity_create(self.state, body)
        self.assertNotIn('personal_directory', record)
        self.assertNotIn('personal_directory', record['definition'])
        self.assertEqual(Path(record['private_tree']),
                         self.root / 'identities/legacy/.knowledge')
        self.assertTrue((self.root / 'identities/legacy/agent.json').is_file())
        self.assertEqual(context.identity_directory(self.root, record),
                         self.root / 'identities/legacy')

    async def test_invalid_personal_directory_is_rejected_before_mutation(self):
        bad = dict(self.body, personal_directory=str(self.station / 'station-owned.txt'))
        with self.assertRaisesRegex(ValueError, 'personal_directory must be a directory'):
            await service.identity_create(self.state, bad)
        self.assertIsNone(self.get('identities', 'agent'))
        for value in ('', '   ', None, 7):
            with self.assertRaises(ValueError):
                service._personal_directory(value)

if __name__ == '__main__':
    unittest.main()
