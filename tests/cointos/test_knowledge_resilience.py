import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from cointos import context, knowledge


FAKE_KT_SCRIPT = r"""#!{python}
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path.cwd() / '.knowledge'
GLOBAL_ROOT = Path(os.environ['KT_GLOBAL_ROOT']) if os.environ.get('KT_GLOBAL_ROOT') else None
INLINE_RE = re.compile(r'!\[\[([^\]\n]+)\]\]')


def rev_for(text):
    return 'rev_' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]


def parse_addr(addr):
    scope, sep, rel = addr.partition(':')
    if not sep:
        scope, rel = 'local', addr
    if scope == 'local':
        return 'local', rel, ROOT / rel
    if scope == 'global' and GLOBAL_ROOT is not None:
        return 'global', rel, GLOBAL_ROOT / rel
    roots = json.loads(Path(os.environ['KT_CONFIG']).read_text()).get('roots', {{}})
    for name, spec in roots.items():
        if scope in (name, spec['path']):
            return scope, rel, Path(spec['path']) / rel
    raise SystemExit(f'unknown scope: {{addr}}')


def open_leaf(addr, seen=None):
    seen = set() if seen is None else seen
    scope, rel, path = parse_addr(addr)
    canonical = f'{{scope}}:{{rel}}'
    if not path.is_file():
        raise SystemExit(f'missing leaf: {{canonical}}')
    source = path.read_text(encoding='utf-8')
    inlines = []

    def repl(match):
        target = match.group(1).strip()
        if ':' not in target:
            target = f'{{scope}}:{{target}}'
        tscope, trel, tpath = parse_addr(target)
        taddr = f'{{tscope}}:{{trel}}'
        if taddr in seen:
            raise SystemExit(f'cycle: {{taddr}}')
        sub = open_leaf(taddr, seen | {{canonical}})
        inlines.append({{'address': taddr, 'revision': sub['revision']}})
        inlines.extend(sub['inlines'])
        return (
            f'<!-- kt:inline begin {{taddr}} revision={{sub["revision"]}} -->\n'
            f'[Begin inline: {{taddr}}; revision={{sub["revision"]}}]\n'
            f'{{sub["rendered"]}}\n'
            f'<!-- kt:inline end -->\n'
        )

    rendered = INLINE_RE.sub(repl, source)
    return {{
        'address': canonical,
        'revision': rev_for(source),
        'source': source,
        'rendered': rendered,
        'inlines': inlines,
    }}


args = sys.argv[1:]
if not args:
    raise SystemExit('no command')
cmd = args[0]
if cmd == 'init':
    ROOT.mkdir(parents=True, exist_ok=True)
    target = ROOT / 'where/am/i.md'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(args[1], encoding='utf-8')
elif cmd == 'open':
    addr = args[-1]
    print(json.dumps(open_leaf(addr)))
elif cmd == 'info':
    print('=== global:how/to/use/knowledgetrees.md ===')
    print('Generated knowledge-tree procedure.')
    print(open_leaf('local:where/am/i.md')['rendered'])
elif cmd == 'add':
    idx = args.index('--')
    question, answer = args[idx + 1], args[idx + 2]
    rel = '/'.join(question.lower().split()) + '.md'
    target = ROOT / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(answer, encoding='utf-8')
    print(f'local:{{rel}}')
elif cmd == 'rewrite':
    idx = args.index('--')
    addr, revision, answer = args[idx + 1], args[idx + 2], args[idx + 3]
    _, _, path = parse_addr(addr)
    current = rev_for(path.read_text(encoding='utf-8'))
    if current != revision:
        raise SystemExit('revision mismatch')
    path.write_text(answer, encoding='utf-8')
    print(rev_for(answer))
elif cmd == 'renew':
    addr, revision = args[1], args[2]
    _, _, path = parse_addr(addr)
    text = path.read_text(encoding='utf-8')
    path.write_text(text, encoding='utf-8')
    print(rev_for(text))
elif cmd == '--lean':
    query = ' '.join(args[1:]).lower()
    hits = [str(p.relative_to(ROOT)) for p in ROOT.rglob('*.md') if query in p.read_text(encoding='utf-8').lower()]
    print('\n'.join(hits))
else:
    raise SystemExit(f'unsupported cmd: {{cmd}}')
"""


def write_script(directory, name, content):
    path = Path(directory) / name
    path.write_text(content, encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


class KnowledgeContextResilienceTests(unittest.TestCase):
    def setUp(self):
        knowledge._STARTUP.clear()
        self.script_dir = tempfile.TemporaryDirectory()
        self.kt_path = write_script(
            self.script_dir.name,
            'fake-kt',
            FAKE_KT_SCRIPT.format(python=sys.executable),
        )
        self.env_patch = patch.dict(os.environ, {'COINTOS_KT': self.kt_path})
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        knowledge._STARTUP.clear()
        self.script_dir.cleanup()

    def _event(self, seq=1, **overrides):
        base = {
            'id': f'evt_{seq}',
            'seq': seq,
            'at': seq,
            'stream': 'chat',
            'type': 'message.received',
            'publisher': 'user',
            'payload': {'text': f'message {seq}'},
        }
        base.update(overrides)
        return base

    def test_cache_invalidation_recovers_when_inlined_file_is_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context.register(root, {'id': 'agent', 'context': 'Persona alpha.'})
            _, first = context.configuration(root)
            self.assertIn('Persona alpha.', first)
            self.assertIn('Events are observations', first)

            # Remove the inline from where/am/i.md and delete the previously-cached dependency file.
            leaf = knowledge.read(root, 'local:where/am/i.md')
            knowledge.run(
                root,
                'rewrite',
                '--print-revision',
                '--',
                'local:where/am/i.md',
                leaf['revision'],
                'Persona alpha updated without inline.',
            )
            (root / '.knowledge' / 'how/to/handle/events.md').unlink()

            # Before fix: FileNotFoundError forever from stale _STARTUP cache.
            _, second = context.configuration(root)
            self.assertIn('Persona alpha updated without inline.', second)
            self.assertNotIn('Events are observations', second)

    def test_primary_inline_failure_is_visible_and_retries_through_kt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); missing_global=root/'missing-global'
            context.register(root,{'id':'agent','context':'Indispensable identity.'},global_tree=missing_global)
            leaf=knowledge.read(root,'local:where/am/i.md',missing_global)
            knowledge.run(root,'rewrite','--print-revision','--','local:where/am/i.md',
                leaf['revision'],'Indispensable identity.\n\n![[global:shared/optional.md]]',global_tree=missing_global)
            with self.assertRaisesRegex(ValueError,'startup knowledge unavailable'):
                context.configuration(root,missing_global)
            (missing_global/'shared').mkdir(parents=True)
            (missing_global/'shared/optional.md').write_text('Restored global guidance.')
            _,text=context.configuration(root,missing_global)
            self.assertIn('Indispensable identity.',text)
            self.assertIn('Restored global guidance.',text)


    def test_missing_secondary_startup_leaf_warns_without_stopping_but_all_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context.register(root, {'id': 'agent', 'context': 'Core persona.'})
            cfg_path = root / 'agent.json'
            cfg = json.loads(cfg_path.read_text())
            cfg['startup_knowledge'] = ['where/am/i.md', 'optional/missing.md']
            cfg_path.write_text(json.dumps(cfg))

            _, text = context.configuration(root)
            self.assertIn('Core persona.', text)
            self.assertIn('[Missing optional startup knowledge: local:optional/missing.md', text)

            # If ZERO startup leaves exist, do not invent a fake identity.
            cfg['startup_knowledge'] = ['optional/missing.md']
            cfg_path.write_text(json.dumps(cfg))
            with self.assertRaisesRegex(ValueError, 'startup knowledge unavailable'):
                context.configuration(root)

    def test_unavailable_kt_never_bypasses_the_knowledge_interface(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);context.register(root,{'id':'agent','context':'Keep this persona.'})
            knowledge._STARTUP.clear()
            with patch.dict(os.environ,{'COINTOS_KT':'/missing/generated-kt'}):
                with self.assertRaisesRegex(ValueError,'startup knowledge unavailable'):
                    context.configuration(root)
            with patch.object(knowledge.subprocess,'run',side_effect=__import__('subprocess').TimeoutExpired('kt',30)):
                with self.assertRaisesRegex(ValueError,'startup knowledge unavailable'):
                    context.configuration(root)
            _,text=context.configuration(root)
            self.assertIn('Keep this persona.',text)


    def test_required_persona_remains_required_when_secondary_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);context.register(root,{'id':'agent','context':'Core persona.'})
            with self.assertRaisesRegex(ValueError,'startup knowledge unavailable'):
                knowledge.startup(root,{'startup_knowledge':['missing.md','how/to/handle/events.md']})


    def test_valid_changing_startup_is_returned_without_caching(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);context.register(root,{'id':'agent','context':'Active persona.'})
            knowledge._STARTUP.clear();real_read=knowledge.read
            def changing_read(directory,value,global_tree=None):
                leaf=real_read(directory,value,global_tree)
                path=root/'.knowledge/where/am/i.md';path.write_text(path.read_text()+'\n')
                return leaf
            with patch.object(knowledge,'read',side_effect=changing_read):
                _,text=context.configuration(root)
            self.assertIn('Active persona.',text)
            self.assertEqual(knowledge._STARTUP,{})

    def test_find_kt_falls_back_to_user_bin_when_path_is_minimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            kt_bin = fake_home / '.local/bin/kt'
            kt_bin.parent.mkdir(parents=True)
            kt_bin.write_text('#!/bin/sh\n')
            kt_bin.chmod(0o755)
            with patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=False), \
                 patch.object(knowledge.os.environ, 'get', side_effect=lambda k, d=None: None if k == 'COINTOS_KT' else os.environ.get(k, d)), \
                 patch.object(knowledge.shutil, 'which', return_value=None), \
                 patch.object(knowledge.Path, 'home', return_value=fake_home):
                self.assertEqual(knowledge._find_kt(), str(kt_bin))


    def test_packet_repairs_stale_or_corrupt_event_projection_and_allows_spawn_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            definition = {'id': 'agent', 'backend': 'local', 'context': 'Identity.'}
            evt1 = self._event(1)
            context.packet(root, definition, [evt1], evt1)

            # Corrupt/reformat cached projection file on disk.
            proj = root / 'events/evt_1.json'
            proj.write_text('{corrupt partial write', encoding='utf-8')

            # Before fix: ValueError('immutable event projection changed') forever.
            pkt = context.packet(root, definition, [evt1], evt1)
            self.assertIn('message 1', pkt['text'])
            self.assertEqual(json.loads(proj.read_text())['seq'], 1)

            # Spawn retry where the same job request ID gets an updated seq after crash.
            retry_evt = self._event(2, id='evt_1', payload={'text': 'message 1'})
            pkt2 = context.packet(root, definition, [retry_evt], retry_evt)
            self.assertIn('message 1', pkt2['text'])
            self.assertEqual(json.loads(proj.read_text())['seq'], 2)

    def test_selected_without_include_key_and_malformed_brief_and_none_delivery_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            definition = {
                'id': 'agent',
                'context': 'Identity.',
                'event_history': {'max_events': 5, 'trim_events': 2},
            }
            bad_tg = self._event(1, type='telegram.message', payload={'message': {'from': None, 'text': None}})
            no_dict = self._event(2, type='telegram.message', payload='raw-string-payload')
            pkt = context.packet(root, definition, [bad_tg, no_dict], no_dict)
            self.assertIn('raw-string-payload', pkt['text'])
            self.assertIn('[attachment]', context.brief(bad_tg, root / 'events/evt_1.json'))

            # None optional fields in agent.json / stream / subscription do not crash.
            cfg_path = root / 'agent.json'
            cfg = json.loads(cfg_path.read_text())
            cfg.update(event_delivery=None, stream_event_delivery=None, compaction=None, startup_knowledge=None)
            cfg_path.write_text(json.dumps(cfg))
            loaded, text = context.configuration(root)
            self.assertIn('Identity.', text)
            self.assertEqual(
                context.delivery_mode(loaded, {'id': 'chat', 'delivery_mode': None}, {'delivery_mode': None}),
                'inject',
            )

    def test_partial_legacy_migration_crash_recovery_and_reconciliation_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            knowledge.bootstrap(root, 'Migrated persona.')
            (root / 'legacy').mkdir(exist_ok=True)
            (root / 'legacy/identity.md').write_text('Migrated persona.', encoding='utf-8')
            # Simulate crash where legacy file was moved to archive before agent.json dropped 'instructions'.
            (root / 'agent.json').write_text(json.dumps({'id': 'agent', 'instructions': 'identity.md'}), encoding='utf-8')

            config, text = context.configuration(root)
            self.assertNotIn('instructions', config)
            self.assertEqual(config['startup_knowledge'], ['where/am/i.md'])
            self.assertIn('Migrated persona.', text)



if __name__ == '__main__':
    unittest.main()
