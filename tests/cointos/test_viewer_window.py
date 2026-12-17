"""Generated popup singleton ownership; no desktop process or agent is launched."""
import json
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from cointos import viewer_window as windows


class ViewerWindow(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='generated-viewer-window-')
        self.path=Path(self.temp.name)/'viewer.json'
    def tearDown(self):self.temp.cleanup()

    def test_pending_launch_and_claimed_window_prevent_duplicate_popups(self):
        with patch.object(windows.shutil,'which',return_value='/generated/terminal'),patch('cointos_scheduler.viewer.desktop_environment',return_value={}),patch.object(windows.subprocess,'run') as popen:
            self.assertTrue(windows.popup(self.path,'Generated',['generated-command']))
            self.assertFalse(windows.popup(self.path,'Generated',['generated-command']))
            ticket=json.loads(self.path.read_text())['ticket']
            with windows.claim(self.path,ticket,'Generated','tui') as owned:
                self.assertTrue(owned)
                with patch.object(windows,'_focus',return_value=True) as focus:
                    self.assertFalse(windows.popup(self.path,'Generated',['generated-command']))
                    focus.assert_called_once_with('Generated')
            self.assertFalse(self.path.exists())
            popen.assert_called_once()
            arguments=popen.call_args.args[0]
            # A dedicated window without a menubar, never a reused tab.
            self.assertEqual(arguments[:5],['/generated/terminal','--window','--hide-menubar','--','generated-command'])
            self.assertNotIn('-fa',arguments);self.assertNotIn('-bg',arguments)
            self.assertNotIn('--geometry',arguments)

    def test_reopening_different_view_replaces_only_verified_owner(self):
        old={'pid':123,'start':'generated-start','title':'Generated','kind':'monitor'}
        self.path.write_text(json.dumps(old))
        with patch.object(windows,'_live',side_effect=[True,True,True,False]),patch.object(windows.os,'kill') as kill,patch.object(windows.time,'sleep'),patch.object(windows.shutil,'which',return_value='/generated/terminal'),patch('cointos_scheduler.viewer.desktop_environment',return_value={}),patch.object(windows.subprocess,'run') as popen:
            self.assertTrue(windows.popup(self.path,'Generated',['generated-command'],'tui'))
        kill.assert_called_once_with(123,signal.SIGTERM);popen.assert_called_once()
        self.assertNotEqual(json.loads(self.path.read_text()).get('ticket'),old.get('ticket'))

    def test_obsolete_delayed_terminal_cannot_claim_replacement(self):
        self.path.write_text(json.dumps({'ticket':'new','created':1}))
        with windows.claim(self.path,'old','Generated','tui') as owned:self.assertFalse(owned)
        self.assertEqual(json.loads(self.path.read_text())['ticket'],'new')

    def test_terminal_launch_failure_removes_pending_reservation(self):
        with patch.object(windows.shutil,'which',return_value='/generated/terminal'),patch('cointos_scheduler.viewer.desktop_environment',return_value={}),patch.object(windows.subprocess,'run',side_effect=subprocess.CalledProcessError(1,['generated-terminal'])):
            with self.assertRaises(subprocess.CalledProcessError):
                windows.popup(self.path,'Generated',['generated-command'])
        self.assertEqual(json.loads(self.path.read_text()),{})

    def test_automatic_open_never_focuses_or_replaces_live_viewer(self):
        self.path.write_text(json.dumps({'pid':123,'start':'generated','kind':'monitor'}))
        with patch.object(windows,'_live',return_value=True),patch.object(windows,'_focus') as focus,patch.object(windows.subprocess,'run') as launch:
            self.assertFalse(windows.popup(self.path,'Generated',['generated-command'],if_closed=True))
        focus.assert_not_called();launch.assert_not_called()

