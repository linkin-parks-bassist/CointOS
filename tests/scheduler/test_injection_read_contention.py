"""Pending-input polling must not contend with unrelated authoritative writes."""
import contextlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from cointos_scheduler import injection, store, worker


class InjectionReadContention(unittest.TestCase):
    def test_reused_boundary_reader_observes_new_commit_and_releases_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            with contextlib.closing(store.reader(root)) as db:
                svc = {'root': root, 'input_notices': {'actor'}, 'injection_reader': db}
                actor = {'id': 'actor'}
                with patch.object(store, 'reader', side_effect=AssertionError('reopen')):
                    self.assertEqual(injection.pending(svc, actor, 1), [])
                    with store.transaction(root) as writer:
                        store.put(writer, 'requests', 'new', dict(
                            id='new', instance='actor', state='queued', mode='inject', admitted_at=2))
                    svc['input_notices'].add('actor')
                    self.assertEqual(injection.pending(svc, actor, 1), ['new'])
                    with contextlib.closing(store.connect(root)) as writer:
                        self.assertEqual(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0], 0)

    def test_boundary_skips_other_owners_and_active_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            with store.transaction(root) as db:
                for key, owner in [('self', 'actor'), ('other', 'sibling'), ('old', 'actor'),
                                   ('z', 'actor'), ('a', 'actor')]:
                    store.put(db, 'requests', key, dict(
                        id=key, instance=owner, state='running', wakes_wait=True,
                        admitted_at=1 if key == 'old' else 10, text='x' * 100000))
            svc = {'root': root, 'input_notices': {'actor'}}
            actor = {'id': 'actor', 'active_request': 'self'}
            queries = []
            reader = store.reader(root)
            reader.set_trace_callback(queries.append)
            with patch.object(store, 'reader', return_value=reader):
                self.assertEqual(injection.pending(svc, actor, 5), ['z', 'a'])
            with contextlib.closing(store.reader(root)) as db:
                plan = [row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + queries[0])]
            self.assertTrue(any('requests_admission_status' in line for line in plan), plan)
            self.assertEqual(injection.pending(svc, actor, 10), [])
            self.assertIn('actor', svc['input_notices'])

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
