import json
from pathlib import Path
import tempfile
import unittest
from cointos import context


class Windows(unittest.TestCase):
    def events(self,n):
        return [{'id':'evt_'+str(i),'seq':i,'at':i,'stream':'chat','type':'message.received',
            'publisher':'user','payload':{'text':'message '+str(i)}} for i in range(1,n+1)]

    def test_batch_rotation_matches_coin_and_preserves_retained_prefix(self):
        config={'max_events':20,'trim_events':7,'include':[{'stream':'chat'}]}
        self.assertEqual(len(context.window(self.events(19),config)),19)
        self.assertEqual([v['seq'] for v in context.window(self.events(20),config)],list(range(8,21)))
        self.assertEqual([v['seq'] for v in context.window(self.events(26),config)],list(range(8,27)))
        self.assertEqual([v['seq'] for v in context.window(self.events(27),config)],list(range(15,28)))
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'test','context':'identity instructions','event_history':config}
            before=context.packet(directory,definition,self.events(18),self.events(18)[-1])
            after=context.packet(directory,definition,self.events(19),self.events(19)[-1])
            self.assertEqual(after['context']['history'][:17],before['context']['history'])
            self.assertEqual(after['context']['history'][17]['content'],before['text'])
            current=Path(directory)/'events/evt_19.json'
            self.assertEqual(json.loads(current.read_text())['payload']['text'],'message 19')
            self.assertTrue((Path(directory)/'agent.json').exists())
            self.assertIn('identity instructions',context.knowledge.read(directory,'local:where/am/i.md')['source'])
            self.assertFalse((Path(directory)/'identity.md').exists())
            # Explicit config changes are read from disk, not an obsolete database copy.
            path=Path(directory)/'agent.json';value=json.loads(path.read_text())
            value['event_history'].update(max_events=5,trim_events=2);path.write_text(json.dumps(value))
            context.packet(directory,definition,self.events(20),self.events(20)[-1])
            self.assertLessEqual(len(json.loads((Path(directory)/'context/window.json').read_text())['events']),5)

    def test_large_event_text_and_configurable_projection_limit(self):
        body='begin '+('event detail ' * 800)+' end'
        event=self.events(1)[0];event['payload']['text']=body
        default=context.brief(event,Path('/generated/event.json'))
        self.assertIn(body[:1000],default)
        self.assertIn('Full event: /generated/event.json',default)
        self.assertLess(len(default),len(body))
        with tempfile.TemporaryDirectory() as directory:
            config={'max_events':5,'trim_events':2,'include':[{'stream':'chat'}],'max_event_chars':12000}
            packet=context.packet(directory,{'id':'long-event','event_history':config},[event],event)
            self.assertIn(' '.join(body.split()),packet['text'])
            self.assertEqual(json.loads((Path(directory)/'events/evt_1.json').read_text())['payload']['text'],body)
        for invalid in (0,-1,True,'8192'):
            with self.assertRaises(ValueError):context.policy({**config,'max_event_chars':invalid})

    def test_scoped_history_does_not_copy_other_streams(self):
        config={'max_events':5,'trim_events':2,'include':[{'stream':'chat','equals':{'publisher':'user'}}]}
        values=self.events(3);values[0]['publisher']='other';values[1]['stream']='private'
        self.assertEqual([v['seq'] for v in context.selected(values,config)],[3])

    def test_full_duplex_telegram_history_shares_batch_window(self):
        config={'max_events':20,'trim_events':7,'include':[
            {'stream':'telegram.a.inbox'}, {'stream':'telegram.a.receipts'}]}
        events=self.events(27)
        for event in events:
            sent=event['seq'] % 2 == 0
            event.update(stream='telegram.a.'+('receipts' if sent else 'inbox'),
                type='telegram.message.delivered' if sent else 'telegram.message')
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'duplex','event_history':config}
            first=context.packet(directory,definition,events,events[17])
            second=context.packet(directory,definition,events,events[18])
            self.assertEqual(second['context']['history'][:-1],first['context']['history'])
            self.assertEqual(second['context']['history'][-1]['content'],first['text'])
            context.packet(directory,definition,events,events[-1])
            selected=json.loads((Path(directory)/'context/window.json').read_text())['events']
            self.assertEqual(selected,['evt_'+str(i) for i in range(15,28)])
            self.assertTrue((Path(directory)/'events/evt_2.json').exists())

    def test_telegram_briefs_carry_telegrams_own_message_id(self):
        inbox={'id':'evt_tg','seq':1,'at':0,'stream':'telegram.a.inbox','type':'telegram.message','publisher':'source:a.telegram',
            'payload':{'route':'bound','message':{'message_id':142,'from':{'id':7},'text':'react to this'}}}
        self.assertIn('Telegram message received from 7 (telegram message_id 142): react to this',context.brief(inbox,Path('/e.json')))
        receipt={'id':'evt_rc','seq':2,'at':0,'stream':'telegram.a.receipts','type':'telegram.message.delivered','publisher':'a',
            'payload':{'method':'sendMessage','text':'my reply','receipt':{'ok':True,'result':{'message_id':143}}}}
        self.assertIn('Telegram delivery of sendMessage (telegram message_id 143): my reply',context.brief(receipt,Path('/r.json')))
        bare={'id':'evt_bare','seq':3,'at':0,'stream':'telegram.a.inbox','type':'telegram.message','publisher':'source:a.telegram',
            'payload':{'route':'bound','message':{'from':None,'text':None}}}
        self.assertIn('[attachment]',context.brief(bare,Path('/b.json')))
        self.assertNotIn('message_id',context.brief(bare,Path('/b.json')))

    def test_telegram_reply_context_is_injected(self):
        event = self.events(1)[0]
        message = {'message_id': 142, 'from': {'id': 7}, 'text': 'Yes, do that'}
        event.update(type='telegram.message', payload={'message': message})
        for original, quote, expected in (
            ({'text': 'Run the checks?'}, None, ': Run the checks?'),
            ({'caption': 'Review this image?'}, None, ': Review this image?'),
            ({'text': 'Full message'}, {'text': 'Selected quote'}, ': Selected quote'),
            ({}, None, ''),
        ):
            with self.subTest(original=original, quote=quote), tempfile.TemporaryDirectory() as directory:
                message.update(reply_to_message={'message_id': 141, **original}, quote=quote)
                packet = context.packet(directory, {'id': 'agent'}, [event], event)
                self.assertIn(
                    'Yes, do that | Reply to Telegram message (telegram message_id 141)' + expected + '\n',
                    packet['text'],
                )

    def test_telegram_first_action_guidance_is_only_in_live_user_message(self):
        first, second = self.events(2)
        first.update(type='telegram.message', publisher='source:telegram',
                     payload={'route': 'bound', 'message': {'from': {'id': 1}, 'text': 'Check the logs'}})
        second.update(type='telegram.message', publisher='source:telegram',
                      payload={'route': 'health-sidecar', 'message': first['payload']['message']})
        definition = {'id': 'agent', 'event_history': {'max_events': 5, 'trim_events': 1,
                                                       'include': [{'stream': 'chat'}]}}
        with tempfile.TemporaryDirectory() as directory:
            packet = context.packet(directory, definition, [first], first)
            self.assertIn('Acknowledge the specific request', packet['text'])
            self.assertIn('tools.cointos.send_message', packet['text'])
            self.assertIn('reply_to="evt_1"', packet['text'])
            packet = context.packet(directory, definition, [first, second], second)
            self.assertNotIn('tools.cointos.send_message', packet['text'])
            self.assertIn('Check the logs', packet['context']['history'][0]['content'])
            self.assertNotIn('tools.cointos.send_message', packet['context']['history'][0]['content'])

    def test_brief_wraps_body_with_blank_lines(self):
        event = self.events(1)[0]
        rendered = context.brief(event, Path('/generated/event.json'))
        self.assertIn('\n\nmessage 1\n\nFull event: /generated/event.json', rendered)

    def test_changed_execution_binding_refuses_instead_of_ignoring_config(self):
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'agent','backend':'local','context':'identity'}
            context.register(directory,definition)
            path=Path(directory)/'agent.json';config=json.loads(path.read_text());config['backend']='hosted';path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError,'rebind'):
                context.packet(directory,definition,self.events(1),self.events(1)[0])
