# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Functional bounded source reads on exact M2 task/request baselines."""
from test_v620_m1 import M1Fixture
from test_v620_m2_source_commit import SourceCommitTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
import copy
import json
import time
from unittest import mock

class ReadRoutesTests(M1Fixture):
    for _name,_fn in vars(SourceCommitTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def read_request(self,f,**kw):
        request=self.request(f,**{'context_id':f.source_context,**kw});request.pop('operation_id',None);return request

    def prepared_cursor(self,f):
        out=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(out['ok'],out)
        f.source_context=out['data']['context_id'];return out['data']['cursor']

    def test_expansion_registers_request_bound_superset_usable_for_source_save(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);self.saved(f)
                refs=[{'kind':'task','id':'WEEK-SOURCE','version':1,'sections':['content','history']}]
                out=f.core.execute('expand_records',self.read_request(f,refs=refs));self.assertTrue(out['ok'],out)
                self.assertTrue(out['durable_committed']);self.assertTrue(out['data']['mutation_ready'])
                self.assertEqual(out['data']['records'][0]['status'],'current');self.assertTrue(out['data']['records'][0]['history'])
                self.assertEqual(out['data']['superset_of'],f.source_context)
                ticket=self.context(f,out['data']['context_id']);old=self.context(f,f.source_context)
                for key in ('active_request_id','intent_revision','input_revision','input_set_hash','request_binding_revision'):
                    self.assertEqual(ticket[key],old[key])
                self.assertTrue(set(json.dumps(x,sort_keys=True) for x in json.loads(old['dependency_manifest_json']))<=set(json.dumps(x,sort_keys=True) for x in json.loads(ticket['dependency_manifest_json'])))
                f.source_context=out['data']['context_id'];f.source_plan,_=self.reserve(f,typ='source_operation')
                next_save=self.source_request(f);next_save['mutations'][0].update(action='update',expected_version=1)
                self.saved(f,next_save)

    def test_source_deltas_do_not_export_request_content_and_keep_receipt_groups(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);cursor=self.prepared_cursor(f);req,saved=self.saved(f)
                before=self.sqlstate(f)
                out=f.core.execute('memory_changes',self.read_request(f,cursor=cursor,max_events=1));self.assertTrue(out['ok'],out)
                self.assertEqual(before,self.sqlstate(f));data=out['data']
                self.assertTrue(data['mutation_ready']);self.assertEqual(data['context_id'],f.source_context)
                self.assertEqual([x['id'] for x in data['changes']],['WEEK-SOURCE'])
                self.assertEqual(data['changes'][0]['operation_id'],req['operation_id'])
                self.assertEqual(data['changes'][0]['receipt_id'],saved['receipt_id'])
                self.assertNotIn('completion_conditions',json.dumps(data));self.assertNotIn(f.active_request_id,[x['id'] for x in data['changes']])
                self.assertEqual(data['changes'][0]['details']['active_request_ref'],req['active_request_ref'])
                next_out=f.core.execute('memory_changes',self.read_request(f,cursor=data['next_cursor']))
                self.assertTrue(next_out['ok'],next_out);self.assertEqual(next_out['data']['changes'],[])

    def test_general_expansion_denies_current_and_historical_intent_bytes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);refs=[{'kind':'task','id':f.active_request_id,'version':v} for v in (1,self.current(f)['ref']['record_version'])]
                out=f.core.execute('expand_records',self.read_request(f,refs=refs));self.assertTrue(out['ok'],out)
                self.assertEqual([x['status'] for x in out['data']['records']],['denied','denied'])
                self.assertNotIn('completion_conditions',json.dumps(out['data']));self.assertNotIn('objective',json.dumps(out['data']['records']))

    def test_new_pending_input_and_stale_reference_refuse_both_read_routes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);cursor=self.prepared_cursor(f)
                for operation,fields in [('expand_records',{'refs':[]} ),('memory_changes',{'cursor':cursor})]:
                    q=self.read_request(f,**fields);q['active_request_ref']['record_version']+=1
                    before=self.sqlstate(f);out=f.core.execute(operation,q)
                    self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_REQUEST');self.assertEqual(before,self.sqlstate(f))
                CaptureTests().observe(f)
                for operation,fields in [('expand_records',{'refs':[]} ),('memory_changes',{'cursor':cursor})]:
                    q=self.read_request(f,**fields);before=self.sqlstate(f);out=f.core.execute(operation,q)
                    self.assertFalse(out['ok'],out);self.assertIn(out['error']['code'],{'REQUEST_CAPTURE_PENDING','STALE_REQUEST'});self.assertEqual(before,self.sqlstate(f))

    def test_tampered_cursor_rejects_and_explicit_baseline_uses_fresh_confirmation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);cursor=self.prepared_cursor(f)
                q=self.read_request(f,cursor=cursor+'broken');before=self.sqlstate(f)
                bad=f.core.execute('memory_changes',q);self.assertFalse(bad['ok'],bad);self.assertEqual(bad['error']['code'],'REBASE_REQUIRED');self.assertEqual(before,self.sqlstate(f))
                q['baseline_if_needed']=True;out=f.core.execute('memory_changes',q)
                self.assertTrue(out['ok'],out);self.assertTrue(out['data']['mutation_ready']);self.assertTrue(out['data']['current_input_confirmed'])
                self.assertNotEqual(out['data']['context_id'],f.source_context)
                del f.core.recovery_input_attestor
                bad=f.core.execute('memory_changes',q);self.assertFalse(bad['ok'],bad);self.assertFalse(bad['data']['mutation_ready'])

    def test_expansion_final_deadline_rolls_back_and_postcommit_error_keeps_known_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                for point,committed in [('m2_expand_context_registered',False),('m2_expand_context_committed',True)]:
                    f=self.ready(profile);before=self.query(f,'SELECT * FROM pm_contexts');q=self.read_request(f,refs=[])
                    def fail(name,**kw):
                        if name==point:raise f.module.PMError('DEADLINE_EXCEEDED','Injected final observer/deadline boundary')
                    with mock.patch.object(f.core,'fault',side_effect=fail):out=f.core.execute('expand_records',q)
                    self.assertFalse(out['ok'],out);self.assertIs(out['durable_committed'],committed);self.assertFalse(out['data']['mutation_ready']);self.assertIsNone(out['data']['mutation_context_id'])
                    contexts=self.query(f,'SELECT * FROM pm_contexts');self.assertEqual(len(contexts),len(before)+int(committed))
                    if committed:self.assertTrue(out['data']['context_id'])

    def test_budget_overflow_never_registers_truncated_expansion(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);before=self.query(f,'SELECT * FROM pm_contexts')
                refs=[{'kind':'task','id':'WEEK-SOURCE','version':1} for _ in range(50)]
                out=f.core.execute('expand_records',self.read_request(f,refs=refs,budget={'max_bytes':2048}))
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE');self.assertEqual(before,self.query(f,'SELECT * FROM pm_contexts'))

    def test_expansion_hash_mismatch_and_foreign_task_context_refuse(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);self.saved(f);q=self.read_request(f,refs=[{'kind':'task','id':'WEEK-SOURCE','version':1,'payload_sha256':'0'*64}])
                before=self.sqlstate(f);out=f.core.execute('expand_records',q);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_DEPENDENCY');self.assertEqual(before,self.sqlstate(f))
                q=self.read_request(f,refs=[],context_id='CTX-foreign');before=self.sqlstate(f);out=f.core.execute('expand_records',q)
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REBASE_REQUIRED');self.assertEqual(before,self.sqlstate(f))

    def test_actual_cli_and_registered_mcp_read_routes_use_same_current_binding(self):
        from test_v620_m2_adapters_complete import AdapterCompleteTests
        a=AdapterCompleteTests()
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);cursor=self.prepared_cursor(f);self.saved(f)
                req=self.read_request(f,refs=[{'kind':'task','id':'WEEK-SOURCE','version':1}])
                proc,out=a.child(f,'expand_records',req);self.assertEqual(proc.returncode,0,(proc.stderr,out));self.assertTrue(out['ok'],out)
                self.assertEqual(out['data']['records'][0]['record']['id'],'WEEK-SOURCE')
                calls=a.registry(a.server(f));out=calls['memory_call']('memory_changes',self.read_request(f,cursor=cursor),str(f.root))
                self.assertTrue(out['ok'],out);self.assertEqual([x['id'] for x in out['data']['changes']],['WEEK-SOURCE'])
                bad=self.read_request(f,cursor=cursor);bad['agent_id']='foreign'
                before=self.sqlstate(f);out=calls['memory_call']('memory_changes',bad,str(f.root));self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'OWNER_MISMATCH');self.assertEqual(before,self.sqlstate(f))

    def test_historical_expansion_is_exact_and_stale_dependency_needs_rebaseline(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);self.saved(f)
                out=f.core.execute('expand_records',self.read_request(f,refs=[{'kind':'task','id':'WEEK-SOURCE','version':1}]))
                self.assertTrue(out['ok'],out);old=out['data']['context_id'];cursor=out['data']['cursor']
                f.source_plan,_=self.reserve(f,typ='source_operation');q=self.source_request(f);q['mutations'][0].update(action='update',expected_version=1);self.saved(f,q)
                f.source_context=old
                read=f.core.execute('memory_changes',self.read_request(f,cursor=cursor));self.assertTrue(read['ok'],read)
                self.assertTrue(read['data']['rebaseline_required']);self.assertFalse(read['data']['mutation_ready']);self.assertIsNone(read['data']['context_id'])
                self.prepared_cursor(f)
                historical=f.core.execute('expand_records',self.read_request(f,refs=[{'kind':'task','id':'WEEK-SOURCE','version':1,'sections':['history']}]))
                self.assertTrue(historical['ok'],historical);record=historical['data']['records'][0]
                self.assertEqual(record['status'],'historical');self.assertFalse(record['record']['current']);self.assertEqual([x['version'] for x in record['history']],[1,2])

    def test_unknown_expansion_publication_does_not_invent_context_authority(self):
        f=self.ready('offline-copy');before=self.query(f,'SELECT * FROM pm_contexts');original=f.legacy._streamed_atomic_copy;fired=[]
        def uncertain(src,dest,*args,**kw):
            result=original(src,dest,*args,**kw)
            if str(dest)==str(f.db) and not fired:
                fired.append(True);raise f.module.PMError('COMMIT_UNKNOWN','Synthetic expansion publication acknowledgement lost',commit_state='unknown')
            return result
        from compat_publication import copy_publication
        with copy_publication(f.core,uncertain):out=f.core.execute('expand_records',self.read_request(f,refs=[]))
        self.assertTrue(fired);self.assertFalse(out['ok'],out);self.assertEqual(out['commit_state'],'unknown');self.assertIsNone(out['durable_committed'])
        self.assertFalse(out['data']['mutation_ready']);self.assertIsNone(out['data']['context_id']);self.assertFalse(out['retry_safe'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_contexts')),len(before)+1)

    def test_original_deadline_is_rechecked_at_both_expansion_commit_boundaries(self):
        for profile in PROFILES:
            for point,committed in [('m2_expand_context_registered',False),('m2_expand_context_committed',True)]:
                with self.subTest(profile=profile,point=point):
                    f=self.ready(profile);before=self.query(f,'SELECT * FROM pm_contexts')
                    def exhaust(name,**kw):
                        if name==point:f.core.deadline=time.monotonic()-1
                    with mock.patch.object(f.core,'fault',side_effect=exhaust):out=f.core.execute('expand_records',self.read_request(f,refs=[]))
                    self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STORAGE_BUSY')
                    self.assertIs(out['durable_committed'],committed);self.assertFalse(out['data']['mutation_ready'])
                    self.assertEqual(len(self.query(f,'SELECT * FROM pm_contexts')),len(before)+int(committed))

    def second_source(self,f):
        from test_v620_m2_process_matrix import ProcessMatrixTests
        t=ProcessMatrixTests.second_run(self,f);cap=CaptureTests();cap.observe(t);body=cap.body(t)
        body['scope']['task_id']='TASK-B';body['required_outputs']=['batch-manifest']
        body['completion_conditions']=[{'condition_id':'source-saved','validator':'manifest_fields_equal','output_id':'batch-manifest','expected':{'summary':'Weekly batch 21–27 September 2026'}}]
        out=t.core.execute('request_capture',cap.capture_request(t,body=body));self.assertTrue(out['ok'],out);t.active_request_id=body['active_request_id']
        t.source_plan,_=self.reserve(t,typ='source_operation');self.adapter(t);context=t.core.execute('prepare_context',self.prepare_request(t));self.assertTrue(context['ok'],context);t.source_context=context['data']['context_id']
        request=self.source_request(t);request['mutations'][0]['id']='FOREIGN-SOURCE';request['output_records']['batch-manifest'][0]['id']='FOREIGN-SOURCE'
        self.saved(t,request);return t

    def test_backfill_refuses_foreign_scope_and_implicit_selection_queues_only_owned_sources(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);self.saved(f);t=self.second_source(f)
                q=self.request(f,context_id=f.source_context,confirmed=True,provider_permission=True,refs=[{'kind':'task','id':'FOREIGN-SOURCE'}])
                before=self.sqlstate(f);bad=f.core.execute('request_backfill',q)
                self.assertFalse(bad['ok'],bad);self.assertEqual(bad['error']['code'],'SCOPE_MISMATCH');self.assertEqual(before,self.sqlstate(f))
                q=self.request(f,context_id=f.source_context,confirmed=True,provider_permission=True)
                out=f.core.execute('request_backfill',q);self.assertTrue(out['ok'],out)
                jobs=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(out['receipt_id'],))
                self.assertEqual([json.loads(x['target_json'])['id'] for x in jobs],['WEEK-SOURCE'])
                for job in jobs:self.assertNotIn('completion_conditions',job['payload_json'])

    def test_expansion_and_delta_scope_exclude_other_task_sources_without_global_cursor_stall(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);cursor=self.prepared_cursor(f);self.saved(f);self.second_source(f)
                out=f.core.execute('expand_records',self.read_request(f,refs=[{'kind':'task','id':'FOREIGN-SOURCE','version':1}]))
                self.assertTrue(out['ok'],out);self.assertEqual(out['data']['records'],[{'ref':{'kind':'task','id':'FOREIGN-SOURCE','version':1},'status':'denied'}])
                seen=[]
                for _ in range(10):
                    read=f.core.execute('memory_changes',self.read_request(f,cursor=cursor,max_events=1));self.assertTrue(read['ok'],read)
                    seen+=read['data']['changes'];cursor=read['data']['next_cursor']
                    if not read['data']['has_more']:break
                self.assertFalse(read['data']['has_more']);self.assertEqual([x['id'] for x in seen],['WEEK-SOURCE'])
                self.assertEqual(read['data']['last_scanned_change_id'],read['data']['snapshot_change_id'])
