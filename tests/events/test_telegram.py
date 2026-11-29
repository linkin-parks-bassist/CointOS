"""Provider file access stays inside the actual actor station."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent_events import telegram


class FileGrants(unittest.TestCase):
    def test_home_cwd_does_not_grant_protected_sibling_or_override_explicit_roots(self):
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp);projects=home/'Projects';projects.mkdir();protected=home/'Personal';protected.mkdir()
            (protected/'private').write_text('generated private fixture')
            config=telegram.bind({'file_root':str(home),'user_id':1,'chat_id':1},
                {'directory':str(home),'filesystem_roots':[str(projects)]})
            with patch.object(telegram.api,'request') as request:
                with self.assertRaisesRegex(ValueError,'outside'):
                    telegram.call(config,'telegram_sendDocument',{'document':{'path':str(protected/'private')}})
                with self.assertRaisesRegex(ValueError,'granted'):
                    telegram.call(config,'telegram_download_file',{'file_id':'generated','destination':str(protected/'new')})
                request.assert_not_called()

    def test_upload_read_and_download_write_grants_are_independent(self):
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp);reads=home/'read';reads.mkdir();writes=home/'write';writes.mkdir()
            (reads/'document').write_text('generated readable file');(writes/'document').write_text('generated write-only file')
            config=telegram.bind({'file_root':str(home),'user_id':1,'chat_id':1},
                {'directory':str(home),'filesystem_roots':[],'read_paths':[str(reads)],'knowledge_write':[str(writes)]})
            with patch.object(telegram,'credentials',return_value='generated'),patch.object(telegram.api,'request',return_value={'ok':True}) as request:
                self.assertTrue(telegram.call(config,'telegram_sendDocument',{'document':{'path':str(reads/'document')}})['ok'])
                with self.assertRaisesRegex(ValueError,'outside'):
                    telegram.call(config,'telegram_sendDocument',{'document':{'path':str(writes/'document')}})
                with self.assertRaisesRegex(ValueError,'granted'):
                    telegram.call(config,'telegram_download_file',{'file_id':'generated','destination':str(reads/'new')})
                request.assert_called_once()
            self.assertEqual(config['file_write_roots'],[str(writes)])
            readonly=telegram.bind({'file_root':str(home)}, {'directory':str(home),'filesystem_roots':[],'read_paths':[str(reads)]})
            self.assertNotIn('telegram_download_file',{item['name'] for item in telegram.catalog(readonly)})

    def test_nested_upload_cannot_read_parent_station(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            child = root / 'job'; child.mkdir()
            outside = root / 'ungranted.txt'; outside.write_text('generated fixture')
            config = telegram.bind({'file_root': str(root), 'user_id': 1, 'chat_id': 1},
                                   {'directory': str(child), 'filesystem_roots': [str(child)]})
            with patch.object(telegram.api, 'request') as request:
                with self.assertRaisesRegex(ValueError, 'outside'):
                    telegram.call(config, 'telegram_sendMediaGroup', {'media': [
                        {'type': 'document', 'media': {'path': str(outside)}}]})
                request.assert_not_called()

    def test_symlink_upload_and_download_escape_refused_before_network(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            child = root / 'job'; child.mkdir()
            (child / 'escape').symlink_to(root, target_is_directory=True)
            config = {'file_root': str(child), 'user_id': 1, 'chat_id': 1}
            with patch.object(telegram.api, 'request') as request:
                with self.assertRaises(ValueError):
                    telegram.call(config, 'telegram_sendDocument',
                                  {'document': {'path': str(child / 'escape' / 'other')}})
                with self.assertRaises(ValueError):
                    telegram.call(config, 'telegram_download_file',
                                  {'file_id': 'generated', 'destination': str(child / 'escape' / 'download')})
                request.assert_not_called()

    def test_disjoint_grants_keep_text_and_catalog_but_deny_local_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = telegram.bind({'file_root': str(root / 'one'),'user_id':1,'chat_id':1},
                                   {'directory': str(root / 'two'), 'filesystem_roots': [str(root / 'two')]})
            self.assertIsNone(config['file_root'])
            self.assertIn('telegram_sendMessage',{item['name'] for item in telegram.catalog(config)})
            with patch.object(telegram,'credentials',return_value='generated'),patch.object(telegram.api,'request',return_value={'ok':True}) as request:
                self.assertTrue(telegram.call(config,'telegram_sendMessage',{'text':'Generated reply'})['ok'])
                with self.assertRaisesRegex(ValueError,'file grant'):
                    telegram.call(config,'telegram_sendDocument',{'document':{'path':str(root/'one/file')}})
                with self.assertRaisesRegex(ValueError,'file grant'):
                    telegram.call(config,'telegram_download_file',{'file_id':'generated','destination':str(root/'two/new')})
                request.assert_called_once()
