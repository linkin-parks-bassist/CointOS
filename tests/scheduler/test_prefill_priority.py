import unittest
from unittest import mock

from cointos_scheduler import control_socket, scheduler


class PrefillShare(unittest.TestCase):
    """Initial prefill gets a bounded boost; decoders keep their floor."""

    SLOTS = 2000

    def _run(self, contenders, slots=None):
        slots = self.SLOTS if slots is None else slots
        counts = {item['id']: 0 for item in contenders}
        longest = run = 0
        for slot in range(slots):
            selected = scheduler.pick(contenders, slot + 0.5, 1.0)
            counts[selected] += 1
            if selected == 'prefill':
                run += 1
                longest = max(longest, run)
            else:
                run = 0
        return counts, longest

    def test_low_priority_initial_prefill_gets_about_75_percent_without_stalling_decoder(self):
        contenders = [
            {'id': 'prefill', 'owner': 'prefill', 'priority': 2, 'initial_prefill': True},
            {'id': 'decode', 'owner': 'decode', 'priority': 1000},
        ]
        counts, longest = self._run(contenders)
        share = counts['prefill'] / self.SLOTS
        self.assertGreater(share, 0.70)
        self.assertLess(share, 0.80)
        self.assertGreater(counts['decode'] / self.SLOTS, 0.20)
        # The decoder keeps making progress: no 64-slice gap without it.
        self.assertLess(longest, 64)

    def test_normal_priorities_resume_once_initial_prefill_is_false(self):
        plain = [{'id': 'prefill', 'owner': 'prefill', 'priority': 2},
                 {'id': 'decode', 'owner': 'decode', 'priority': 1000}]
        flagged = [{**plain[0], 'initial_prefill': False},
                   {**plain[1], 'initial_prefill': False}]
        for slot in range(500):
            now = slot + 0.5
            self.assertEqual(scheduler.pick(plain, now, 1.0),
                             scheduler.pick(flagged, now, 1.0))
        counts, _ = self._run(flagged)
        self.assertLess(counts['prefill'] / self.SLOTS, 0.02)
        self.assertGreater(counts['decode'] / self.SLOTS, 0.97)


class PrefillChunk(unittest.TestCase):
    """control_socket.step batches initial prefill more aggressively."""

    def _drive(self, config, state=None, held=()):
        held = list(held)
        calls = []

        def fake(config_, op, **body):
            calls.append((op, body))
            if op == 'info':
                return {'resident_switch': True, 'identity': 'fixture', 'resident_state_bytes': 0}
            if op == 'render':
                return {'tokens': list(range(10000)), 'prompt': '<|im_start|>assistant\n'}
            if op == 'select':
                return {'tokens': held[:]}
            if op == 'prefill':
                held[:] = body['tokens'][:]
                return {'held': len(held), 'prefill_tokens': len(held), 'prefill_seconds': 0.0}
            raise AssertionError(op)

        with mock.patch.object(control_socket, 'call', side_effect=fake):
            result = control_socket.step(
                config, 'owner', {'messages': [{'role': 'user', 'content': 'hi'}]}, state)
        return result, calls

    def _config(self, **updates):
        return {'socket': '/unused', 'namespace': 'fixture', 'model': 'fixture',
                'identity': 'fixture', 'read_chunk_tokens': 1024, 'chunk_tokens': 32, **updates}

    def _prefill(self, calls):
        return [body for op, body in calls if op == 'prefill'][0]

    def test_initial_prefill_uses_four_times_the_read_chunk(self):
        result, calls = self._drive(self._config())
        self.assertFalse(result['done'])
        prefill = self._prefill(calls)
        self.assertEqual(prefill['max_input_tokens'], 4096)
        self.assertEqual(len(prefill['tokens']), 4096)

    def test_initial_prefill_chunk_is_configurable(self):
        result, calls = self._drive(self._config(initial_prefill_chunk_tokens=8192))
        self.assertFalse(result['done'])
        prefill = self._prefill(calls)
        self.assertEqual(prefill['max_input_tokens'], 8192)
        self.assertEqual(len(prefill['tokens']), 8192)

    def test_decode_uses_the_normal_read_chunk(self):
        state = {'engine_identity': 'fixture', 'shared': 0, 'retained': 0,
                 'prompt': list(range(10000)), 'generated': [7], 'text': '', 'reasoning': '',
                 'reader': {}, 'started': 0, 'prompt_guard': 0,
                 'decode_seconds': 0, 'prefill_seconds': 0, 'prefill_tokens': 0}
        result, calls = self._drive(self._config(), state, held=list(range(5000)))
        self.assertFalse(result['done'])
        prefill = self._prefill(calls)
        self.assertEqual(prefill['max_input_tokens'], 1024)
        self.assertEqual(len(prefill['tokens']), 6024)


if __name__ == '__main__':
    unittest.main()
