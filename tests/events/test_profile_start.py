"""Starting profile controllers must not release explicit agent holds."""
import unittest
from unittest.mock import patch,call
from agent_events import trial

class ProfileStart(unittest.TestCase):
    def test_start_uses_existing_profile_without_creating_config_or_resuming_agents(self):
        with patch.object(trial,'PROFILE','generated'),patch.object(trial,'UNITS',['runtime-fixture','events-fixture']), patch.object(trial,'RURL','http://runtime-fixture'),patch.object(trial,'EURL','http://events-fixture'),patch.object(trial.subprocess,'run') as run,patch.object(trial,'wait') as wait,patch.object(trial,'api',side_effect=AssertionError('must not control inhabitants')):
            self.assertEqual(trial.start()['profile'],'generated')
        self.assertEqual(run.call_args_list,[call(['systemctl','--user','start','runtime-fixture'],check=True),call(['systemctl','--user','start','events-fixture'],check=True)])
        self.assertEqual(wait.call_args_list,[call('http://runtime-fixture'),call('http://events-fixture')])
