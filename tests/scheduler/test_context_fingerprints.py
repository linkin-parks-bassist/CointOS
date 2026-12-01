"""Generated metadata distinguishes native, tool and selected-packet prefix changes."""
import contextlib
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from cointos_scheduler import context, service, store


class ContextFingerprints(unittest.TestCase):
    def test_component_changes_without_retaining_prompt_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = store.initialize(Path(directory))
            instance = {'id': 'generated-instance', 'active_request': 'first'}
            request = {'id': 'anchor', 'text': 'generated-event', 'context': {
                'version': 1, 'instructions': 'CANARY_PRIVATE_STARTUP',
                'history': [{'role': 'user', 'content': 'CANARY_PRIVATE_HISTORY'}]}}
            native = {'messages': [{'role': 'system', 'content': 'CANARY_NATIVE_ENV_ONE'},
                                   {'role': 'user', 'content': request['text']}],
                      'tools': [{'type': 'function', 'function': {'name': 'generated_tool',
                                 'description': 'CANARY_PRIVATE_TOOL', 'parameters': {'type': 'object'}}}]}

            def record(body, packet=request):
                projected = context.project(body, packet, native_anchor_offset=0)
                service._record_context(root, instance, packet, body, projected)
                with contextlib.closing(store.connect(root)) as db:
                    result = store.require(db, 'contexts', instance['id'])
                self.assertNotIn('CANARY_', json.dumps(result))
                return result, projected

            first, first_projection = record(native)
            self.assertIsNone(first['component_changes']['native_system'])
            self.assertIsNone(first['component_changes']['tools'])
            # Existing deployments already have packet_digest: only that component
            # is comparable until the new native/tools baseline has been recorded.
            continued = deepcopy(native)
            continued['messages'] += [{'role': 'assistant', 'content': 'CANARY_PRIVATE_ANSWER'},
                                      {'role': 'user', 'content': 'CANARY_NEW_EVENT'}]
            instance['active_request'] = 'second'
            second, second_projection = record(continued)
            self.assertEqual(second_projection['messages'][:len(first_projection['messages'])], first_projection['messages'])
            self.assertEqual(second['component_changes'], {'native_system': False, 'tools': False, 'packet': False})
            self.assertEqual(second['prefix_digest'], first['prefix_digest'])
            self.assertEqual(second['compared_to_request'], 'first')
            self.assertEqual(second['native_system_messages'], 1)

            changed_env = deepcopy(continued)
            changed_env['messages'][0]['content'] = 'CANARY_NATIVE_ENV_TWO'
            env, _ = record(changed_env)
            self.assertEqual(env['component_changes'], {'native_system': True, 'tools': False, 'packet': False})
            changed_tools = deepcopy(changed_env)
            changed_tools['tools'][0]['function']['parameters']['required'] = ['new_field']
            tools, _ = record(changed_tools)
            self.assertEqual(tools['component_changes'], {'native_system': False, 'tools': True, 'packet': False})
            changed_packet = deepcopy(request)
            changed_packet['context']['instructions'] = 'CANARY_CHANGED_STARTUP'
            packet, _ = record(changed_tools, changed_packet)
            self.assertEqual(packet['component_changes'], {'native_system': False, 'tools': False, 'packet': True})
            self.assertNotEqual(packet['prefix_digest'], tools['prefix_digest'])
