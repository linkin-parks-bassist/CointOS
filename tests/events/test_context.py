import json
from pathlib import Path
import tempfile
import unittest
from agent_events import context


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

    def test_changed_execution_binding_refuses_instead_of_ignoring_config(self):
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'agent','backend':'local','context':'identity'}
            context.register(directory,definition)
            path=Path(directory)/'agent.json';config=json.loads(path.read_text());config['backend']='hosted';path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError,'rebind'):
                context.packet(directory,definition,self.events(1),self.events(1)[0])
