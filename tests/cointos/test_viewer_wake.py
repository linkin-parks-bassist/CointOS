"""A runtime wake opens a viewer without making desktop health an execution gate."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from cointos import service, storage


class ViewerWake(unittest.IsolatedAsyncioTestCase):
    async def test_wake_routes_identity_and_job_and_failure_is_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            root=storage.initialize(directory)
            with storage.transaction(root) as db:
                storage.put(db,'identities','agent',{'id':'agent','state':'active','instance':'persistent'})
                for owner,ephemeral in [('persistent',False),('child',True)]:
                    storage.put(db,'actors',owner,{'identity':'agent','ephemeral':ephemeral})
                # Viewers open only for live jobs.
                storage.put(db,'ephemera','child',{'id':'child','parent':'agent','state':'running'})
            state={'root':root,'config':{'viewer_profile':'generated'}}
            process=AsyncMock();process.returncode=0;process.communicate.return_value=(b'',b'')
            with patch.object(service.asyncio,'create_subprocess_exec',return_value=process) as launch:
                service.wake_viewer(state,{'kind':'request.accepted','owner':'persistent'})
                service.wake_viewer(state,{'kind':'request.running','owner':'persistent'})
                await asyncio.gather(*state['viewer_tasks'].values())
                self.assertEqual(launch.call_count,1)
                command=launch.call_args.args
                self.assertIn('--if-closed',command);self.assertIn('--identity',command)
                self.assertNotIn('--job',command)
                service.wake_viewer(state,{'kind':'request.running','owner':'child'})
                await asyncio.gather(*state['viewer_tasks'].values())
                self.assertEqual(launch.call_args.args[-2:],('--job','child'))
            with patch.object(service.asyncio,'create_subprocess_exec',side_effect=OSError('generated desktop unavailable')):
                service.wake_viewer(state,{'kind':'request.running','owner':'persistent'})
                await asyncio.gather(*state['viewer_tasks'].values())
            with contextlib.closing(storage.connect(root)) as db:
                self.assertFalse(storage.get(db,'service_status','viewer.persistent')['ok'])
                self.assertEqual(storage.get(db,'identities','agent')['state'],'active')
                identity=storage.get(db,'identities','agent')
            with storage.transaction(root) as db:
                storage.put(db,'identities','agent',{**identity,'state':'paused'})
            with patch.object(service.asyncio,'create_subprocess_exec') as launch:
                service.wake_viewer(state,{'kind':'request.running','owner':'persistent'})
                self.assertFalse(state['viewer_tasks']);launch.assert_not_called()
