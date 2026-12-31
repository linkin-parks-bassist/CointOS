import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cointos import context, knowledge

class CoordinatorTemplate(unittest.TestCase):
    def test_adapted_coin_guidance_formats_and_uses_existing_tools(self):
        template=(Path(__file__).resolve().parents[2]/'templates/coordinator.md').read_text()
        prompt=template.format(name='Generatedcoin',station='/generated/station')
        for instruction in ('coordinator for your assigned domain','spawn_ephemeral','ephemeral_status','finish_obligation',
                'send_message','schedule_event','timezone','distinct stable event/message IDs',
                'Treat related Telegram bursts about the same in-flight task as one request',
                'copy/move/destination','Filtering with head'):
            self.assertIn(instruction,prompt)
        self.assertNotIn('this whole computer',prompt)
        self.assertNotIn('Telegram coordinator',prompt)
        self.assertNotIn('For every new user-origin Telegram message, your very first tool call must be reply',prompt)
        self.assertNotIn('use report_result',prompt)
        self.assertNotIn('Finish with done',prompt)
        self.assertNotIn('Delegate requested machine jobs to system Operators',prompt)
        self.assertIn('not sent to Telegram',prompt)


class Startup(unittest.TestCase):
    def test_bootstrap_leaves_stay_within_kt_word_limit_and_inline_required_guidance(self):
        leaves = (knowledge.COMMON, knowledge.USER_MESSAGES, knowledge.OBLIGATIONS,
                  knowledge.RECOVERY, knowledge.TASKS)
        for body in leaves:
            self.assertLessEqual(len(body.split()), 500)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            context.register(root, {'id': 'generated-limit', 'context': 'Generated persona.'})
            _, startup = context.configuration(root)
            self.assertIn('![[how/to/handle/user/messages.md]]', knowledge.read(root, 'local:how/to/handle/events.md')['source'])
            self.assertIn('![[how/to/handle/ongoing/obligations.md]]', knowledge.read(root, 'local:how/to/handle/events.md')['source'])
            self.assertIn('backend-agnostic primitives', startup)
            self.assertIn('Use obligations to inspect retained ongoing user instructions', startup)
            self.assertIn('Generated persona.', startup)

    def test_long_persona_splits_under_word_cap_and_keeps_startup_guidance(self):
        persona = ' '.join(f'Assignment instruction {i}.' for i in range(1, 201))
        self.assertGreater(len(persona.split()), 500)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            context.register(root, {'id': 'generated-long', 'context': persona})
            for leaf in (root / '.knowledge').rglob('*.md'):
                self.assertLessEqual(len(leaf.read_text().split()), 500, leaf)
            orientation = knowledge.read(root, 'local:where/am/i.md')
            self.assertLessEqual(len(orientation['source'].split()), 500)
            self.assertIn('![[where/am/i/instructions/1.md]]', orientation['source'])
            _, startup = context.configuration(root)
            self.assertIn('Assignment instruction 1.', startup)
            self.assertIn('Assignment instruction 200.', startup)
            self.assertIn('Events are observations', startup)
            self.assertIn('backend-agnostic primitives', startup)

    def test_legacy_long_persona_migrates_without_reconciliation_error(self):
        persona = ' '.join(f'Legacy assignment clause {i}.' for i in range(1, 151))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            knowledge.initialize(root)
            (root / 'identity.md').write_text(persona)
            (root / 'agent.json').write_text(json.dumps({'id': 'generated', 'instructions': 'identity.md'}))
            config, startup = context.configuration(root)
            self.assertEqual(config['startup_knowledge'], ['where/am/i.md'])
            self.assertIn('Legacy assignment clause 1.', startup)
            self.assertIn('Legacy assignment clause 150.', startup)
            self.assertFalse((root / 'identity.md').exists())
            for leaf in (root / '.knowledge').rglob('*.md'):
                self.assertLessEqual(len(leaf.read_text().split()), 500, leaf)

    def test_common_rules_inline_rare_rules_retrieved_only_when_needed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);context.register(root,{'id':'generated','context':'Generated persona.'})
            _,startup=context.configuration(root)
            self.assertIn('Generated persona.',startup)
            self.assertIn('Events are observations',startup)
            self.assertNotIn('new session does not authorize repeating',startup)
            common=knowledge.read(root,'local:how/to/handle/events.md')
            knowledge.run(root,'rewrite','--print-revision','--','local:how/to/handle/events.md',common['revision'],'Changed common event guidance.')
            _,changed=context.configuration(root);self.assertIn('Changed common event guidance.',changed)
            with patch.object(knowledge,'run',wraps=knowledge.run) as calls:
                self.assertEqual(context.configuration(root)[1],changed)
                self.assertEqual(calls.call_count,0)
                rare=knowledge.read(root,'local:how/to/recover/from/context/exhaustion.md')
                knowledge.run(root,'rewrite','--print-revision','--','local:how/to/recover/from/context/exhaustion.md',rare['revision'],'Changed rare-event procedure.')
                count=calls.call_count
                self.assertEqual(context.configuration(root)[1],changed)
                self.assertEqual(calls.call_count,count)

    def test_info_runs_in_personal_folder_independently_of_station(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'personal';station=Path(temporary)/'station';station.mkdir()
            context.register(root,{'id':'generated-info','context':'Unique personal orientation.'})
            knowledge._STARTUP.clear()
            with patch.object(knowledge,'run',wraps=knowledge.run) as calls:
                _,startup=context.configuration(root)
            self.assertTrue(any(call.args[:3]==(root,'info','--no-prove') for call in calls.call_args_list))
            self.assertIn(str(root.resolve()),startup)
            self.assertIn(str(root.resolve()/'.knowledge'),startup)
            self.assertIn('Unique personal orientation.',startup)
            self.assertIn('how/to/use/knowledgetrees.md',startup)

    def test_new_identity_startup_explains_telegram_reply_delivery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            context.register(root,{'id':'generated-telegram','context':'Generated Telegram helper persona.'})
            _,startup=context.configuration(root)
            self.assertIn('Generated Telegram helper persona.',startup)
            self.assertIn('Hub/dashboard-chat',startup)
            self.assertIn('mailbox:dashboard-chat',startup)
            self.assertIn('telegram.message',startup)
            self.assertIn('source, event identity',startup)
            self.assertIn('backend-agnostic primitives',startup)
            self.assertIn('cointos MCP tool reply({"message_ids":[142],"text":"your reply"})',startup)
            self.assertIn('reply({"message_ids":[142],"text":""})',startup)
            self.assertIn('does not mark received Telegram messages handled',startup)
            self.assertIn('Telegram-specific tools are telegram_*',startup)
            self.assertIn('read_attachment',startup)
            self.assertIn('final assistant text stays in the internal transcript',startup)
            self.assertIn('not delivered to Hub/dashboard-chat or Telegram',startup)
            self.assertIn('If the reply tool is unavailable or fails',startup)
            self.assertIn('external acceptance receipt',startup)

    def test_verification_metadata_does_not_rewrite_model_prefix(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);context.register(root,{'id':'generated','context':'Generated persona.'})
            before=context.configuration(root)[1]
            common=knowledge.read(root,'local:how/to/handle/events.md')
            knowledge.run(root,'renew','local:how/to/handle/events.md',common['revision'])
            self.assertEqual(context.configuration(root)[1],before)

    def test_address_scope_rejects_outside_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with patch.object(knowledge,'run') as commands:
                for value in ('/home/other/private.md','local:../outside.md','another:where/am/i.md','global:../outside.md'):
                    with self.assertRaises(ValueError):knowledge.read(root,value)
                commands.assert_not_called()

    def test_legacy_persona_moves_to_private_tree_without_losing_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);knowledge.initialize(root)
            (root/'identity.md').write_text('Retained generated persona.')
            (root/'agent.json').write_text(json.dumps({'id':'generated','instructions':'identity.md'}))
            config,startup=context.configuration(root)
            self.assertIn('Retained generated persona.',startup)
            self.assertEqual(config['startup_knowledge'],['where/am/i.md'])
            self.assertFalse((root/'identity.md').exists())
            self.assertEqual((root/'legacy/identity.md').read_text(),'Retained generated persona.')

    def test_custom_startup_requires_reconciliation_and_keeps_legacy_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);knowledge.initialize(root)
            original=knowledge.read(root,'local:where/am/i.md')
            knowledge.run(root,'rewrite','--print-revision','--','local:where/am/i.md',original['revision'],'A different user-authored startup.')
            (root/'identity.md').write_text('Legacy persona that is not covered.')
            (root/'agent.json').write_text(json.dumps({'id':'generated','instructions':'identity.md'}))
            with self.assertRaisesRegex(ValueError,'reconciliation'):context.configuration(root)
            self.assertTrue((root/'identity.md').exists())
            self.assertEqual(knowledge.read(root,'local:where/am/i.md')['source'].strip(),'A different user-authored startup.')

    def test_standalone_bootstrap_matches_public_procedure_and_isolated_grants(self):
        canonical=Path('/home/david/Projects/knowledgetrees/example/how/to/use/knowledgetrees.md')
        bundled=Path(knowledge.__file__).with_name('knowledge_bootstrap.md')
        if canonical.is_file():self.assertEqual(bundled.read_bytes(),canonical.read_bytes())
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'identity';root.mkdir()
            env=knowledge.environment(root)
            registry=json.loads(Path(env['KT_CONFIG']).read_text())
            self.assertEqual(registry['roots'],{'global':{'path':env['KT_GLOBAL_ROOT'],'access':'allow'}, **{name:{'path':str(root),'access':'allow'} for name,root in knowledge.system_trees().items()}})
            self.assertTrue(Path(env['KT_ACCESS_STATE_DIR']).is_relative_to(root))
            self.assertEqual((Path(env['KT_GLOBAL_ROOT'])/'how/to/use/knowledgetrees.md').read_bytes(),bundled.read_bytes())
            bound=Path(temporary)/'authorized-global';bound.mkdir()
            env=knowledge.environment(root,bound)
            self.assertEqual(json.loads(Path(env['KT_CONFIG']).read_text())['roots']['global'],{'path':str(bound),'access':'allow'})
            self.assertFalse((bound/'how').exists())

    def test_configured_global_info_dependencies_invalidate_startup_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'identity';global_root=Path(temporary)/'authorized-global'
            procedure=global_root/'how/to/use/knowledgetrees.md';procedure.parent.mkdir(parents=True)
            procedure.write_text('Generated first procedure.')
            orientation=global_root/'where/am/i.md';orientation.parent.mkdir(parents=True)
            orientation.write_text('Generated shared orientation.')
            context.register(root,{'id':'generated-global','context':'Retained local persona.'})
            _,before=context.configuration(root,global_root)
            self.assertIn('Generated first procedure.',before)
            procedure.write_text('Generated changed procedure with new guidance.')
            _,after=context.configuration(root,global_root)
            self.assertIn('Generated changed procedure',after)
            self.assertIn('Retained local persona.',after)
            orientation.write_text('Changed authorized global orientation.')
            with patch.object(knowledge,'run',wraps=knowledge.run) as calls:
                context.configuration(root,global_root)
            self.assertTrue(any(call.args[1:3]==('info','--no-prove') for call in calls.call_args_list))
