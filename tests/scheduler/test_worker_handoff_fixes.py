"""Fast functional regression tests for H11 (controller URL precedence) and H12 (observer session rotation)."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import store, worker
from tests.scheduler.test_worker_recovery import _make_proc, _setup_instance


class WorkerHandoffFixesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='worker-handoff-fixes-', dir='/tmp/opencode')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self._old_url = os.environ.get('COINTOS_SCHEDULER_URL')
        self._old_tok = os.environ.get('COINTOS_SCHEDULER_INSTANCE_TOKEN')
        os.environ['COINTOS_SCHEDULER_URL'] = 'http://127.0.0.1:4210'
        os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN'] = 'scripted-token'
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._old_url is None:
            os.environ.pop('COINTOS_SCHEDULER_URL', None)
        else:
            os.environ['COINTOS_SCHEDULER_URL'] = self._old_url
        if self._old_tok is None:
            os.environ.pop('COINTOS_SCHEDULER_INSTANCE_TOKEN', None)
        else:
            os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN'] = self._old_tok

    def test_h11_controller_json_url_overrides_stale_env(self):
        root, _ = _setup_instance(self.root, 'inst-h11')
        controller_path = root / 'controller.json'
        controller = json.loads(controller_path.read_text())
        controller['url'] = 'http://127.0.0.1:4299'
        store.atomic_json(controller_path, controller)

        launched_urls = []

        def fake_launch(directory, instance, config, url, credential):
            launched_urls.append(url)
            with store.transaction(root) as db:
                inst = store.require(db, 'instances', 'inst-h11')
                inst['state'] = 'deleted'
                store.put(db, 'instances', 'inst-h11', inst)
            return _make_proc(lambda: True), 'http://127.0.0.1:5000', {}

        with patch.object(worker, 'launch', side_effect=fake_launch):
            worker.work(root, 'inst-h11')

        self.assertEqual(launched_urls, ['http://127.0.0.1:4299'])

    def test_h11_falls_back_to_env_when_controller_url_absent(self):
        root, _ = _setup_instance(self.root, 'inst-h11-fallback')
        controller_path = root / 'controller.json'
        controller = json.loads(controller_path.read_text())
        controller.pop('url', None)
        store.atomic_json(controller_path, controller)

        launched_urls = []

        def fake_launch(directory, instance, config, url, credential):
            launched_urls.append(url)
            with store.transaction(root) as db:
                inst = store.require(db, 'instances', 'inst-h11-fallback')
                inst['state'] = 'deleted'
                store.put(db, 'instances', 'inst-h11-fallback', inst)
            return _make_proc(lambda: True), 'http://127.0.0.1:5000', {}

        with patch.object(worker, 'launch', side_effect=fake_launch):
            worker.work(root, 'inst-h11-fallback')

        self.assertEqual(launched_urls, ['http://127.0.0.1:4210'])

    def test_h12_observe_follows_rotated_session(self):
        root, _ = _setup_instance(self.root, 'inst-h12')
        with store.transaction(root) as db:
            inst = store.require(db, 'instances', 'inst-h12')
            inst['session'] = 'ses_initial'
            inst['active_request'] = 'req_1'
            store.put(db, 'instances', 'inst-h12', inst)

        class RotatingStream:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                # 1. Event for initial session before rotation.
                yield ('data: ' + json.dumps({
                    'id': 'ev_1', 'type': 'message.part.updated',
                    'data': {'sessionID': 'ses_initial', 'text': 'before'},
                }) + '\n').encode()
                # Rotate session in SQLite (simulating completed_turns == 'discard').
                with store.transaction(root) as db:
                    inst = store.require(db, 'instances', 'inst-h12')
                    inst['session'] = 'ses_rotated'
                    inst['active_request'] = 'req_2'
                    store.put(db, 'instances', 'inst-h12', inst)
                # 2. Late event for deleted initial session must be ignored.
                yield ('data: ' + json.dumps({
                    'id': 'ev_stale', 'type': 'message.part.updated',
                    'data': {'sessionID': 'ses_initial', 'text': 'stale'},
                }) + '\n').encode()
                # 3. Event for newly rotated session must be observed.
                yield ('data: ' + json.dumps({
                    'id': 'ev_2', 'type': 'message.part.updated',
                    'data': {'sessionID': 'ses_rotated', 'text': 'after'},
                }) + '\n').encode()

        with patch.object(worker.urllib.request, 'urlopen', return_value=RotatingStream()):
            worker.observe(root, 'inst-h12', 'http://127.0.0.1:5000', 'scripted-pw', 'ses_initial')

        with contextlib.closing(store.connect(root)) as db:
            outputs = store.events(db, 'inst-h12', kind='output')

        self.assertEqual([e['data']['output']['id'] for e in outputs], ['ev_1', 'ev_2'])
        self.assertEqual([e['data']['request'] for e in outputs], ['req_1', 'req_2'])


if __name__ == '__main__':
    unittest.main()
