"""Durable episode boundaries from generated requests; no agent data or inference."""
import contextlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from cointos_scheduler import context,service,store,privacy

class ContextContinuation(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.root=store.initialize(self.temp.name);self.instance={'id':'generated'};self.now=time.time()
  self.first=self.request('first','First event')
  self.second=self.request('second','Second event')
  self.ancient=[{'role':'user','content':'Ancient pre-episode message'},{'role':'assistant','content':'ANCIENT_TRACE'}]
  self.base=[{'role':'system','content':'Native harness'},*self.ancient]
  self.trace=[{'role':'assistant','tool_calls':[{'id':'generated_call','type':'function','function':{'name':'generated','arguments':'{}'}}]},{'role':'tool','tool_call_id':'generated_call','content':'RECENT_TOOL_TRACE'},{'role':'assistant','content':'Recent reply'}]
  with store.transaction(self.root) as db:
   store.put(db,'requests','first',self.first);store.put(db,'requests','second',self.second)
 def request(self,ident,text,seconds=900):
  return {'id':ident,'instance':'generated','text':text,'context':{'version':1,'instructions':'Frozen identity '+ident,'history':[],'wake':'','continuation_seconds':seconds}}
 def select(self,request,messages,now=None):
  return service._context_episode(self.root,self.instance,request,{'messages':messages},self.now if now is None else now)
 def complete(self,at=None):
  with store.transaction(self.root) as db:
   store.emit(db,'generated','request.complete',{'id':'first'})
   db.execute('UPDATE events SET at=?',(self.now if at is None else at,))
 def cold(self):
  messages=[*self.base,{'role':'user','content':self.first['text']}]
  selected,offset,_,_=self.select(self.first,messages)
  return context.project({'messages':messages},selected,native_anchor_offset=offset)
 def test_recent_event_keeps_frozen_prefix_trace_and_excludes_ancient_history(self):
  cold=self.cold();self.complete()
  body={'messages':[*self.base,{'role':'user','content':self.first['text']},*self.trace,{'role':'user','content':self.second['text']}]}
  selected,offset,_,_=self.select(self.second,body['messages'])
  warm=context.project(body,selected,native_anchor_offset=offset)
  self.assertEqual(selected['id'],'first');self.assertIn(self.trace[1],warm['messages'])
  self.assertNotIn(self.ancient[1],warm['messages'])
  self.assertEqual(warm['messages'][:cold['runtime_prefix_messages']],cold['messages'][:cold['runtime_prefix_messages']])
  self.assertEqual(warm['runtime_prefix_messages'],cold['runtime_prefix_messages'])
 def test_private_cleanup_preserves_recent_anchor_but_reclaims_replaced_anchor(self):
  self.cold();self.complete()
  with store.transaction(self.root) as db:
   store.put(db,'instances','generated',{'id':'generated','privacy':{'diagnostics':False,'completed_turns':'retain'}})
   first=store.require(db,'requests','first');first['state']='complete';store.put(db,'requests','first',first)
   second=store.require(db,'requests','second');second['state']='queued';store.put(db,'requests','second',second)
  privacy.scrub_completed(self.root,'generated')
  messages=[*self.base,{'role':'user','content':self.first['text']},*self.trace,{'role':'user','content':self.second['text']}]
  selected,offset,_,_=self.select(self.second,messages,self.now+56)
  self.assertEqual(selected['id'],'first')
  self.assertIn(self.trace[1],context.project({'messages':messages},selected,native_anchor_offset=offset)['messages'])
  third=self.request('third','Third event')
  with store.transaction(self.root) as db:store.put(db,'requests','third',third)
  self.select(third,[*messages,{'role':'user','content':third['text']}],self.now+901)
  privacy.scrub_completed(self.root,'generated')
  with contextlib.closing(store.connect(self.root)) as db:
   self.assertNotIn('context',store.require(db,'requests','first'))
   self.assertNotIn('text',store.require(db,'requests','first'))
   self.assertIsNone(store.get(db,'transcripts','generated'))
 def test_expired_event_starts_new_cold_boundary_and_restart_retains_pointer(self):
  self.cold();self.complete(self.now-901)
  messages=[*self.base,{'role':'user','content':self.first['text']},*self.trace,{'role':'user','content':self.second['text']}]
  selected,offset,_,_=self.select(self.second,messages)
  self.assertEqual(selected['id'],'second')
  self.assertNotIn(self.trace[1],context.project({'messages':messages},selected,native_anchor_offset=offset)['messages'])
  with contextlib.closing(store.connect(self.root)) as db:self.assertEqual(store.require(db,'context_episodes','generated')['request'],'second')
  again=service._context_episode(Path(self.root),dict(self.instance),self.second,{'messages':messages},self.now+5000)
  self.assertEqual(again[0]['id'],'second')  # same active run never expires halfway through
 def test_warm_admission_does_not_expire_mid_turn_or_after_controller_replacement(self):
  self.cold();self.complete()
  messages=[*self.base,{'role':'user','content':self.first['text']},*self.trace,{'role':'user','content':self.second['text']}]
  selected,offset,key,_=self.select(self.second,messages,self.now+899)
  self.assertEqual(selected['id'],'first')
  # Recovery may no longer contain the second input verbatim. Expiring the
  # warm selection here used to demand a fresh boundary and raise HTTP 400.
  recovered=[{'role':'system','content':'Native harness'},*self.trace,
             {'role':'user','content':'Continue the interrupted turn.'}]
  queries=[]
  connect=store.connect
  def traced(*args,**kwargs):
   db=connect(*args,**kwargs)
   db.set_trace_callback(queries.append)
   return db
  with patch.object(store,'connect',traced):
   again=service._context_episode(Path(self.root),dict(self.instance),self.second,{'messages':recovered},self.now+5000)
  self.assertFalse(any('FROM events' in sql or "kind='contexts'" in sql for sql in queries),queries)
  self.assertEqual((again[0]['id'],again[1],again[2]),('first',offset,key))
  projected=context.project({'messages':recovered},again[0],native_anchor_offset=again[1])
  self.assertIn(self.trace[1],projected['messages'])
  self.assertEqual(projected['runtime_context_anchor_fallback'],'missing-anchor-native-history-retained')
 def test_existing_projection_receipt_migrates_active_warm_admission(self):
  self.cold();self.complete()
  with store.transaction(self.root) as db:
   episode=store.require(db,'context_episodes','generated');episode.pop('active_request',None)
   store.put(db,'context_episodes','generated',episode)
   store.put(db,'contexts','generated',{'request':'second','anchor_request':'first'})
  selected,_,_,_=self.select(self.second,[*self.base,*self.trace],self.now+5000)
  self.assertEqual(selected['id'],'first')
 def test_legacy_context_metadata_bootstraps_recent_anchor_without_reset(self):
  self.complete()
  with store.transaction(self.root) as db:store.put(db,'contexts','generated',{'request':'first'})
  messages=[*self.base,{'role':'user','content':self.first['text']},*self.trace,{'role':'user','content':self.second['text']}]
  selected,offset,_,_=self.select(self.second,messages)
  self.assertEqual(selected['id'],'first')
  self.assertIn(self.trace[1],context.project({'messages':messages},selected,native_anchor_offset=offset)['messages'])
 def test_compaction_marker_follows_anchor_after_original_boundary_is_summarized(self):
  self.cold();self.complete()
  key=store.digest(['generated','first'])
  with store.transaction(self.root) as db:store.put(db,'compactions',key,{'request':'first'})
  messages=[{'role':'system','content':'Native harness'},{'role':'assistant','content':'Generated working summary'},{'role':'user','content':self.second['text']}]
  selected,_,observed_key,compacted=self.select(self.second,messages)
  self.assertEqual(observed_key,key);self.assertIsNotNone(compacted)
  projected=context.after_compaction({'messages':messages},selected)
  self.assertIn(messages[1],projected['messages']);self.assertIn({'role':'system','content':'Frozen identity first'},projected['messages'])
 def test_default_zero_and_ephemeral_preservation_do_not_adopt_persistent_episode(self):
  self.cold();self.complete()
  for change in ({'continuation_seconds':0},{'preserve_native_history':True}):
   current={**self.second,'context':{**self.second['context'],**change}}
   selected,offset,_,_=self.select(current,[*self.base,{'role':'user','content':'First event'},*self.trace,{'role':'user','content':'Second event'}])
   self.assertEqual(selected['id'],'second');self.assertIsNone(offset)
  for value in (-1,float('inf'),float('nan'),True,'900'):
   with self.assertRaises(ValueError):context.validate({**self.first['context'],'continuation_seconds':value})

 def test_shifted_anchor_relocates_and_missing_anchor_preserves_native_work(self):
  self.cold();self.complete()
  shifted=[*self.base,{'role':'user','content':'Generated native metadata insertion'},{'role':'user','content':'First event'},*self.trace,{'role':'user','content':'Second event'}]
  selected,offset,_,_=self.select(self.second,shifted)
  projected=context.project({'messages':shifted},selected,native_anchor_offset=offset)
  self.assertEqual(projected['runtime_context_anchor_fallback'],'relocated-anchor')
  self.assertIn(self.trace[1],projected['messages']);self.assertNotIn(self.ancient[1],projected['messages'])
  missing=[{'role':'system','content':'Native harness'},{'role':'assistant','content':'NATIVE_SUMMARY'},*self.trace,{'role':'user','content':'Second event'}]
  projected=context.project({'messages':missing},selected,native_anchor_offset=offset)
  self.assertEqual(projected['runtime_context_anchor_fallback'],'missing-anchor-native-history-retained')
  self.assertIn(self.trace[1],projected['messages']);self.assertIn(missing[1],projected['messages'])
  self.assertIn({'role':'system','content':'Frozen identity first'},projected['messages'])

 def test_new_cold_episode_with_duplicate_or_missing_anchor_falls_back_to_native_trace(self):
  # Duplicate deliveries of the same event text or a compacted-away boundary
  # on a new cold episode must retain native working state instead of raising
  # a terminal HTTP 400 invalid_request.
  duplicate=[*self.base,{'role':'user','content':'First event'},{'role':'user','content':'First event'}]
  selected,offset,_,_=self.select(self.first,duplicate)
  self.assertEqual(selected['id'],'first')
  self.assertEqual(offset,-1)
  projected=service._project_with_fallback({'messages':duplicate},selected,native_anchor_offset=offset)
  self.assertEqual(projected['runtime_context_anchor_fallback'],'missing-anchor-native-history-retained')
  self.assertIn({'role':'system','content':'Frozen identity first'},projected['messages'])
  # Missing anchor on a new cold episode (e.g. after compaction).
  missing=[{'role':'system','content':'Native harness'},{'role':'assistant','content':'COMPACTED_SUMMARY'},{'role':'user','content':'Other text'}]
  selected2,offset2,_,_=self.select(self.second,missing,self.now+5000)
  self.assertEqual(selected2['id'],'second')
  self.assertEqual(offset2,-1)
  projected2=service._project_with_fallback({'messages':missing},selected2,native_anchor_offset=offset2)
  self.assertEqual(projected2['runtime_context_anchor_fallback'],'missing-anchor-native-history-retained')
  self.assertIn({'role':'assistant','content':'COMPACTED_SUMMARY'},projected2['messages'])
  # Zero continuation_seconds (offset=None) also falls back safely at the gateway boundary.
  zero={**self.second,'context':{**self.second['context'],'continuation_seconds':0}}
  projected3=service._project_with_fallback({'messages':missing},zero,native_anchor_offset=None)
  self.assertEqual(projected3['runtime_context_anchor_fallback'],'missing-anchor-native-history-retained')
