"""Pending-input polling must not contend with unrelated authoritative writes."""
import contextlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from cointos_scheduler import injection, store, worker


class InjectionReadContention(unittest.TestCase):
    def test_native_deduplicated_replay_does_not_interrupt_recovery_as_new_input(self):
        for prior_admission, expected in ((100,[]),(None,['message'])):
            with self.subTest(prior_admission=prior_admission),tempfile.TemporaryDirectory() as tmp:
                root=store.initialize(Path(tmp))
                instance={'id':'actor','state':'idle','active_request':'original'}
                request={'id':'message','instance':'actor','state':'queued','mode':'inject','text':'generated'}
                if prior_admission is not None:request['admitted_at']=prior_admission
                with store.transaction(root) as db:
                    store.put(db,'instances','actor',instance)
                    store.put(db,'requests','message',request)
                # Recovery inference started before the duplicate POST was acknowledged.
                with patch.object(worker,'native',return_value={}),patch.object(worker.time,'time',return_value=300):
                    worker.admit_and_inject(root,'actor','unused','unused','session',[])
                svc={'root':root,'input_notices':{'actor'}}
                self.assertEqual(injection.pending(svc,instance,200),expected)
                with contextlib.closing(store.connect(root)) as db:
                    self.assertEqual(store.require(db,'requests','message')['admitted_at'],prior_admission or 300)

    def test_quiet_active_worker_reads_while_another_writer_is_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=store.initialize(Path(tmp))
            with store.transaction(root) as db:
                store.put(db,'instances','actor',{'id':'actor','state':'idle'})
                for n in range(8):
                    store.put(db,'requests',str(n),{'id':str(n),'instance':'actor',
                        'state':'complete','mode':'inject','text':'retained context '*10000})
            holder=store.connect(root);holder.execute('BEGIN IMMEDIATE')
            done=threading.Event();outcome=[]
            def poll():
                try:outcome.append(worker.admit_and_inject(root,'actor','unused','unused','session',[]))
                except Exception as error:outcome.append(error)
                finally:done.set()
            thread=threading.Thread(target=poll)
            thread.start()
            try:
                self.assertTrue(done.wait(1),'quiet admission poll blocked on another writer')
                self.assertEqual(outcome,[0])
            finally:
                holder.rollback();holder.close();thread.join(2)

    def test_pending_selection_keeps_order_and_queue_wake_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=store.initialize(Path(tmp))
            with store.transaction(root) as db:
                store.put(db,'instances','actor',{'id':'actor','state':'idle'})
                for ident,owner,state,mode,wake in (
                    ('old','actor','complete','inject',False),
                    ('foreign','other','queued','inject',False),
                    ('queue','actor','queued','queue',False),
                    ('first','actor','queued','inject',False),
                    ('second','actor','queued','queue',True)):
                    store.put(db,'requests',ident,{'id':ident,'instance':owner,'state':state,
                        'mode':mode,'wakes_wait':wake,'text':'generated '+ident})
            admitted=[]
            with patch.object(worker,'native',return_value={}) as native:
                self.assertEqual(worker.admit_and_inject(root,'actor','unused','unused','session',admitted),2)
            self.assertEqual(admitted,['first','second'])
            self.assertEqual([c.args[3]['text'] for c in native.call_args_list],['generated first','generated second'])
            with contextlib.closing(store.connect(root)) as db:
                self.assertEqual(store.require(db,'requests','queue')['state'],'queued')
                self.assertEqual(store.require(db,'requests','foreign')['state'],'queued')


if __name__=='__main__':unittest.main()
