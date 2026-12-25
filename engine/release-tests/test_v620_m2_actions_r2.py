# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Checkpoint04-R2: real disposable SQLite, synthetic evidence/faults only.

No provider, host attestation or business action is executed. Public fresh
bootstrap -> notice bind -> capture is the positive fixture for every case.
"""
from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_actions import ActionProgressTests as A, PROFILES
from test_v620_m2_capture import CaptureTests
from test_v620_m2_bootstrap import BootstrapTests
import copy, hashlib, json, os, subprocess, sys, uuid
from pathlib import Path
from unittest import mock

class Corrections(M1Fixture):
    # Reuse fixture helpers, never inherit/recount the parent's test methods.
    for _name,_fn in A.__dict__.items():
        if callable(_fn) and not _name.startswith('test_') and not _name.startswith('__'):
            locals()[_name]=_fn
    del _name,_fn

    def unchanged_refusal(self,f,op,req,codes=None):
        before=self.sqlstate(f)
        out=f.core.execute(op,req)
        self.assertFalse(out['ok'],out)
        if codes:self.assertIn(out['error']['code'],codes,out)
        self.assertEqual(before,self.sqlstate(f),'Refused operation changed a database')
        self.record('r2-refusal',operation=op,request=req,result=out,databases_unchanged=True)
        return out

    def with_predicate(self,profile,value):
        f=self.fresh_captured(profile)
        body=CaptureTests().body(f,rid=f.active_request_id)
        body['completion_conditions'][0]['expected']['probe']=copy.deepcopy(value)
        self.steer(f,'revise',body=body)
        return f

    def predicate_reservation(self,wanted,supplied):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.with_predicate(profile,wanted);q=self.plan_req(f)
                q['action']['expected']['outputs']['batch-manifest']['probe']=supplied
                q['action_sha256']=f.module.digest(q['action'])
                self.unchanged_refusal(f,'request_plan_action',q,{'COMPLETION_EVIDENCE_INCOMPLETE'})

    def predicate_evidence(self,wanted,supplied,external=False):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.with_predicate(profile,wanted);plan,_=self.reserve(f,typ='external_operation' if external else 'artifact')
                if external:
                    e=self.external(f,plan);w=f.core.action_evidence_registry['test.synthetic']['witnesses'][e['witness_id']]
                    w['outputs']['probe']=supplied;e['witness_sha256']=f.module.digest(w)
                else:
                    p,e=self.artifact(f,plan);v=json.loads(p.read_text());v['content']['probe']=supplied
                    p.write_text(json.dumps(v));e['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
                q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest'])
                self.unchanged_refusal(f,'request_progress',q,{'COMPLETION_EVIDENCE_INCOMPLETE'})
                self.assertEqual(self.row(f,plan['action']['action_id'])['state'],'planned')

    def test_reservation_true_is_not_numeric_one(self):self.predicate_reservation(1,True)
    def test_reservation_false_is_not_numeric_zero(self):self.predicate_reservation(0,False)
    def test_reservation_nested_booleans_cannot_weaken_numbers(self):self.predicate_reservation({'rows':[0,{'count':1}]},{'rows':[False,{'count':True}]})
    def test_reservation_numbers_cannot_replace_boolean_requirement(self):self.predicate_reservation({'enabled':[True,False]},{'enabled':[1,0]})
    def test_artifact_true_is_not_one(self):self.predicate_evidence(1,True)
    def test_artifact_false_is_not_zero(self):self.predicate_evidence(0,False)
    def test_artifact_nested_object_and_array_keep_types(self):self.predicate_evidence({'rows':[1,{'valid':False}]},{'rows':[True,{'valid':0}]})
    def test_external_true_is_not_one(self):self.predicate_evidence(1,True,True)
    def test_external_false_is_not_zero(self):self.predicate_evidence(0,False,True)
    def test_external_nested_predicates_keep_types(self):self.predicate_evidence([{'n':0},[1]],[{'n':False},[True]],True)

    def test_evidence_revision_requires_real_integer(self):
        for profile in PROFILES:
            for external in (False,True):
                for bad in (True,1.0,0,-1,'1'):
                    with self.subTest(profile=profile,external=external,bad=repr(bad)):
                        f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='external_operation' if external else 'artifact')
                        if external:
                            e=self.external(f,plan);w=f.core.action_evidence_registry['test.synthetic']['witnesses'][e['witness_id']]
                            w['binding']['intent_revision']=bad;e['witness_sha256']=f.module.digest(w)
                        else:
                            p,e=self.artifact(f,plan);v=json.loads(p.read_text());v['memory_action']['intent_revision']=bad
                            p.write_text(json.dumps(v));e['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
                        self.unchanged_refusal(f,'request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']),{'VALIDATION_ERROR','COMPLETION_EVIDENCE_INCOMPLETE'})

    def test_date_boolean_provenance_not_numeric_in_artifact_or_witness(self):
        for profile in PROFILES:
            for external in (False,True):
                with self.subTest(profile=profile,external=external):
                    f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='external_operation' if external else 'artifact')
                    if external:
                        e=self.external(f,plan);w=f.core.action_evidence_registry['test.synthetic']['witnesses'][e['witness_id']]
                        w['binding']['date_scope']['end_inclusive']=1;e['witness_sha256']=f.module.digest(w)
                    else:
                        p,e=self.artifact(f,plan);v=json.loads(p.read_text());v['memory_action']['date_scope']['end_inclusive']=1
                        p.write_text(json.dumps(v));e['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
                    self.unchanged_refusal(f,'request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e]),{'COMPLETION_EVIDENCE_INCOMPLETE'})

    def test_reservation_date_semantics_keep_boolean_type(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.plan_req(f);q['action']['expected']['date_scope']['end_inclusive']=1;q['action_sha256']=f.module.digest(q['action'])
                self.unchanged_refusal(f,'request_plan_action',q,{'STALE_REQUEST'})

    def test_correct_boolean_numeric_null_and_nested_predicates_pass(self):
        for profile in PROFILES:
            for external in (False,True):
                with self.subTest(profile=profile,external=external):
                    f=self.with_predicate(profile,{'yes':True,'no':False,'n':1,'zero':0,'nested':[None,{'n':2.5,'s':'1'}]})
                    plan,_=self.reserve(f,typ='external_operation' if external else 'artifact')
                    e=self.external(f,plan) if external else self.artifact(f,plan)[1]
                    q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest'])
                    out=f.core.execute('request_progress',q);self.assertTrue(out['ok'],out);self.assert_receipt(f,out)
                    self.assertEqual(self.current(f)['request']['lifecycle'],'active');self.assertEqual(out['data']['completion_state'],'unverified')

    def test_numeric_value_and_object_order_equality_remain_supported(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.with_predicate(profile,{'first':1,'last':[0,2.5]});plan=self.plan_req(f)
                plan['action']['expected']['outputs']['batch-manifest']['probe']={'last':[-0.0,2.5],'first':1.0}
                plan['action_sha256']=f.module.digest(plan['action']);out=f.core.execute('request_plan_action',plan);self.assertTrue(out['ok'],out)
                p,e=self.artifact(f,plan);q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest'])
                out=f.core.execute('request_progress',q);self.assertTrue(out['ok'],out)
                stored=self.row(f,plan['action']['action_id']);b=json.loads(stored['evidence_json'])['reservation']['action']
                self.assertEqual(f.module.digest(b),plan['action_sha256'])
                self.assertIs(type(b['expected']['outputs']['batch-manifest']['probe']['first']),float)

    def test_array_order_string_number_and_null_mismatches_still_refuse(self):
        for wanted,supplied in [([1,2],[2,1]),('1',1),(None,False)]:
            with self.subTest(wanted=repr(wanted)):self.predicate_evidence(wanted,supplied)

    def test_explicit_reuse_rechecks_nested_predicate_types_and_preserves_origin(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.with_predicate(profile,{'flag':[True]});old,_=self.reserve(f);p,e=self.artifact(f,old)
                out=f.core.execute('request_progress',self.observe_req(f,old['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']));self.assertTrue(out['ok'],out)
                origin=self.row(f,old['action']['action_id']);old_id=f.active_request_id
                body=CaptureTests().body(f);body['completion_conditions'][0]['expected']['probe']={'flag':[1]}
                q,new=self.steer(f,'additional',body=body,select_new=True);f.active_request_id=body['active_request_id'];plan,_=self.reserve(f)
                reused={**e,'reuse_from':{'active_request_id':old_id,'intent_revision':origin['intent_revision'],'action_id':origin['action_id'],'payload_sha256':origin['payload_sha256']}}
                self.unchanged_refusal(f,'request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[reused],complete=['batch-manifest']),{'COMPLETION_EVIDENCE_INCOMPLETE'})
                body['completion_conditions'][0]['expected']['probe']={'flag':[True]};self.steer(f,'revise',body=body)
                correct,_=self.reserve(f);out=f.core.execute('request_progress',self.observe_req(f,correct['action']['action_id'],state='verified',evidence=[reused],complete=['batch-manifest']))
                self.assertTrue(out['ok'],out);self.assertEqual(origin,self.row(f,old['action']['action_id']))
                self.assertEqual(self.row(f,correct['action']['action_id'])['intent_revision'],2)

    def control_request(self,f,operation):
        cap=CaptureTests()
        if operation=='request_capture':
            cap.observe(f);return cap.capture_request(f,mode='no_request_change')
        if operation=='request_select':
            s=self.status(f)['data'];return cap.req(f,operation_id=str(uuid.uuid4()),context_generation=f.identity['context_generation'],active_request_ref=self.current(f)['ref'],selected=True,expected_input_revision=s['input_revision'],expected_binding_revision=s['binding_revision'])
        if operation=='request_plan_action':return self.plan_req(f)
        if operation=='request_progress':return self.observe_req(f,self.query(f,'SELECT action_id FROM pm_request_actions')[0]['action_id'])
        if operation=='task_open':
            q=BootstrapTests().open_request(f);q['task_id']='TASK-SECOND';q['scope']['task_id']='TASK-SECOND';return q
        if operation=='notice_bind':
            n=self.notice(f);o=f.core.execute('request_notice',n);self.assertTrue(o['ok'],o)
            return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,'event_id':o['data']['event_id'],'expected_envelope_sha256':o['data']['envelope_sha256'],'task_run_id':f.identity['task_run_id'],'confirmed':True}
        if operation=='notice_resolve_epoch':
            n=self.notice(f);n['store_epoch']=None;o=f.core.execute('request_notice',n)
            self.assertEqual(o['error']['code'],'NOTICE_EPOCH_UNRESOLVED',o)
            _,foundation=self.foundation(f);foundation.request=f.identity2
            path=self.notice_path(f,n['notice']['event_id'],'pending');body=json.loads(path.read_text());body.pop('integrity_sha256')
            return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,'event_id':n['notice']['event_id'],'expected_envelope_sha256':f.module.digest(body),'confirmed':True,'reason':'same_store_after_outage'}
        raise AssertionError(operation)

    def reserved_control(self,operation):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,receipt=self.reserve(f,typ='source_operation');row=self.row(f,plan['action']['action_id'])
                q=self.control_request(f,operation);q['operation_id']=plan['action']['original_operation_id']
                self.unchanged_refusal(f,operation,q,{'IDEMPOTENCY_KEY_REUSE'})
                self.assertEqual(row,self.row(f,plan['action']['action_id']))
                self.assertEqual(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],)),[])
                replay=f.core.execute('request_plan_action',plan);self.assertTrue(replay['ok'],replay);self.assertEqual(replay['receipt_id'],receipt['receipt_id'])

    def test_reserved_uuid_refuses_capture_classification(self):self.reserved_control('request_capture')
    def test_reserved_uuid_refuses_foreground_selection(self):self.reserved_control('request_select')
    def test_reserved_uuid_refuses_action_reservation(self):self.reserved_control('request_plan_action')
    def test_reserved_uuid_refuses_action_progress(self):self.reserved_control('request_progress')
    def test_reserved_uuid_refuses_fresh_task_bootstrap(self):self.reserved_control('task_open')
    def test_reserved_uuid_refuses_notice_bind(self):self.reserved_control('notice_bind')
    def test_reserved_uuid_refuses_epoch_resolution_without_import(self):self.reserved_control('notice_resolve_epoch')

    def test_unrelated_uuid_controls_and_exact_historical_replay_pass(self):
        for profile in PROFILES:
            for operation in ('request_capture','request_select','notice_bind','notice_resolve_epoch','task_open'):
                with self.subTest(profile=profile,operation=operation):
                    f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='source_operation');q=self.control_request(f,operation)
                    out=f.core.execute(operation,q);self.assertTrue(out['ok'],out);self.assert_receipt(f,out)
                    before=self.sqlstate(f);again=f.core.execute(operation,{**q,'request_id':str(uuid.uuid4())})
                    self.assertTrue(again['ok'],again);self.assertEqual(before,self.sqlstate(f));self.assertEqual(again['receipt_id'],out['receipt_id'])
                    self.assertEqual(again['data']['persisted_operation_result'],out['data']['persisted_operation_result'])

    def test_reserved_domain_other_owner_same_epoch_refuses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='source_operation');q=self.control_request(f,'task_open')
                q['host_session_key']='portable:other-session';q['agent_id']='other-agent';q['operation_id']=plan['action']['original_operation_id']
                self.unchanged_refusal(f,'task_open',q,{'IDEMPOTENCY_KEY_REUSE'})

    def test_reserved_domain_different_store_epoch_is_not_global(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='source_operation');g=self.fresh_captured(profile)
                self.assertNotEqual(f.identity2['store_epoch'],g.identity2['store_epoch'])
                q=self.control_request(g,'request_select');q['operation_id']=plan['action']['original_operation_id']
                out=g.core.execute('request_select',q);self.assertTrue(out['ok'],out)
                bad={**q,'operation_id':str(uuid.uuid4()),'store_epoch':f.identity2['store_epoch']}
                self.unchanged_refusal(g,'request_select',bad,{'EPOCH_CHANGED'})

    def test_external_key_namespace_is_not_control_operation_uuid(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);key=str(uuid.uuid4());plan,_=self.reserve(f,typ='external_operation',external_key=key)
                q=self.control_request(f,'request_select');q['operation_id']=key
                out=f.core.execute('request_select',q);self.assertTrue(out['ok'],out)
                self.assertEqual(self.row(f,plan['action']['action_id'])['state'],'planned')

    def test_cli_and_registered_facade_share_reserved_guard(self):
        # Use actual registered function body with only SDK registration stubbed.
        from test_v610_adapters import AdapterTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='source_operation');q=self.control_request(f,'request_select');q['operation_id']=plan['action']['original_operation_id']
                before=self.sqlstate(f)
                argv=[sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'request_select','--request-json','-',
                      '--direct-io' if profile=='local-direct' else '--no-direct-io']
                proc=subprocess.run(argv,input=json.dumps(q),capture_output=True,text=True,timeout=25)
                result=json.loads(proc.stdout);self.assertNotEqual(proc.returncode,0,proc.stderr)
                self.assertEqual(result['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))
                facade,server=AdapterTests.facade(f);facade.DIRECT_IO=(profile=='local-direct')
                result=server.tools['memory_call']('request_select',q,project_root=str(f.root))
                self.assertEqual(result['error']['code'],'IDEMPOTENCY_KEY_REUSE',result);self.assertEqual(before,self.sqlstate(f))
                self.record('r2-cli-and-registered-body',profile=profile,command=argv,stdout=proc.stdout,stderr=proc.stderr,returncode=proc.returncode,registered_result=result,real_transport=False)

    def test_reservation_race_after_read_lookup_refuses_before_mutation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.control_request(f,'request_select')
                g=copy.copy(f);g.identity=copy.deepcopy(f.identity);g.identity2=copy.deepcopy(f.identity2)
                g.identity2.update(host_session_key='portable:peer-reserver',agent_id='peer')
                g.core=f.module.Core(f.legacy,str(f.db),direct_io=profile=='local-direct')
                br=BootstrapTests().open_request(g);br['task_id']='TASK-B';br['scope']['task_id']='TASK-B'
                opened=g.core.execute('task_open',br);self.assertTrue(opened['ok'],opened)
                g.identity.update(task_run_id=opened['data']['task_run_id'],context_generation=0)
                cap=CaptureTests();cap.observe(g);body=cap.body(g);body['scope']['task_id']='TASK-B'
                cr=cap.capture_request(g,body=body);captured=g.core.execute('request_capture',cr);self.assertTrue(captured['ok'],captured)
                g.active_request_id=body['active_request_id'];plan=self.plan_req(g,typ='source_operation',original_operation_id=q['operation_id']);done=[]
                # Independent peer reserves the UUID after A's read preflight but
                # before A's guarded control transaction, without raw table edits.
                orig_coordinate=f.core._coordinate
                import contextlib
                @contextlib.contextmanager
                def coordinate(*args,**kwargs):
                    if not done:
                        done.append(True);self.assertTrue(self.invoke_child(g,'request_plan_action',plan)['ok'])
                    with orig_coordinate(*args,**kwargs):yield
                with mock.patch.object(f.core,'_coordinate',coordinate):out=f.core.execute('request_select',q)
                self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE',out)
                self.assertEqual(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],)),[])
                self.assertEqual(self.row(f,plan['action']['action_id'])['state'],'planned')

    def corrupted_status(self,column,value):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f);aid=plan['action']['action_id']
                body=CaptureTests().body(f,rid=f.active_request_id);body['objective']='An explicitly revised request.';self.steer(f,'revise',body=body)
                good=self.status(f);self.assertTrue(good['ok'],good);self.assertFalse(good['data']['requests'][0]['actions'][0]['applies_to_current_intent'])
                CaptureTests().mutate_db(f,f'UPDATE pm_request_actions SET {column}=? WHERE action_id=?',(value,aid))
                self.unchanged_refusal(f,'request_status',CaptureTests().req(f),{'RECOVERY_REQUIRED','OWNER_MISMATCH'})

    def test_status_refuses_forged_index_intent_revision(self):self.corrupted_status('intent_revision',2)
    def test_status_refuses_forged_original_operation(self):self.corrupted_status('operation_id',str(uuid.uuid4()))
    def test_status_refuses_forged_condition_and_output_indexes(self):
        for column in ('output_refs_json','condition_refs_json'):
            with self.subTest(column=column):self.corrupted_status(column,'["invented"]')
    def test_status_refuses_forged_semantic_index(self):self.corrupted_status('request_sha256','0'*64)

    def test_status_current_and_historical_action_are_readonly_and_unverified(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f);p,e=self.artifact(f,plan)
                out=f.core.execute('request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']));self.assertTrue(out['ok'],out)
                for current in (True,False):
                    if not current:
                        b=CaptureTests().body(f,rid=f.active_request_id);b['objective']='Newer intent.';self.steer(f,'revise',body=b)
                    before=self.sqlstate(f);s=self.status(f);self.assertTrue(s['ok'],s);self.assertEqual(before,self.sqlstate(f))
                    a=s['data']['requests'][0]['actions'][0];self.assertIs(a['applies_to_current_intent'],current)
                    self.assertEqual(a['creating_intent_revision'],1);self.assertEqual(a['reservation']['creating_intent_revision'],1)
                    self.assertEqual(a['evidence_freshness'],'stored_historical_observation_not_revalidated')
                    self.assertEqual(s['data']['completion_state'],'unverified')

    def test_status_refuses_observation_evidence_boolean_index_corruption(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='external_operation');e=self.external(f,plan)
                w=f.core.action_evidence_registry['test.synthetic']['witnesses'][e['witness_id']];w['outputs']['n']=1;e['witness_sha256']=f.module.digest(w)
                out=f.core.execute('request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e]));self.assertTrue(out['ok'],out)
                row=self.row(f,plan['action']['action_id']);data=json.loads(row['evidence_json']);data['current_evidence'][0]['attested_observation']['outputs']['n']=True
                CaptureTests().mutate_db(f,'UPDATE pm_request_actions SET evidence_json=? WHERE action_id=?',(f.module.canonical(data),row['action_id']))
                self.unchanged_refusal(f,'request_status',CaptureTests().req(f),{'RECOVERY_REQUIRED'})

    def test_status_budget_refusal_never_repairs_or_reports_complete(self):
        # 6.7.4: an ordinary status read now comes in full past a too-small budget (with a
        # budget note), still read-only; a guarded recovery read keeps this refusal.
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);self.reserve(f)
                q=CaptureTests().req(f,budget={'max_bytes':2048})
                f.core.pm65_recovery_internal=True
                try:out=self.unchanged_refusal(f,'request_status',q,{'CONTEXT_INCOMPLETE'})
                finally:del f.core.pm65_recovery_internal
                self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data'].get('required_complete',False))
                before=self.sqlstate(f);out=f.core.execute('request_status',CaptureTests().req(f,budget={'max_bytes':2048}))
                self.assertEqual(before,self.sqlstate(f),'A status read changed a database')
                self.assertTrue(out['data']['budget_note']['past_requested_budget'],out)
                self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data'].get('required_complete',False))

    def test_status_missing_original_receipt_and_observation_history_refuse(self):
        for profile in PROFILES:
            for variant in ('reservation','observation'):
                with self.subTest(profile=profile,variant=variant):
                    f=self.fresh_captured(profile);plan,_=self.reserve(f);aid=plan['action']['action_id']
                    if variant=='observation':self.assertTrue(f.core.execute('request_progress',self.observe_req(f,aid))['ok'])
                    row=self.row(f,aid)
                    if variant=='reservation':
                        d=json.loads(row['evidence_json']);d['reservation_receipt_id']='RCPT-'+str(uuid.uuid4())
                        CaptureTests().mutate_db(f,'UPDATE pm_request_actions SET evidence_json=? WHERE action_id=?',(f.module.canonical(d),aid))
                    else:CaptureTests().mutate_db(f,'UPDATE pm_request_actions SET last_observation_operation=? WHERE action_id=?',(str(uuid.uuid4()),aid))
                    self.unchanged_refusal(f,'request_status',CaptureTests().req(f),{'RECOVERY_REQUIRED'})

    def test_rejected_type_then_correct_same_operation_and_replay(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.with_predicate(profile,1);plan,_=self.reserve(f);p,e=self.artifact(f,plan);v=json.loads(p.read_text());v['content']['probe']=True;p.write_text(json.dumps(v));e['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
                q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']);self.unchanged_refusal(f,'request_progress',q,{'COMPLETION_EVIDENCE_INCOMPLETE'})
                v['content']['probe']=1;p.write_text(json.dumps(v));q['action_observations'][0]['evidence'][0]['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
                out=f.core.execute('request_progress',q);self.assertTrue(out['ok'],out);self.assert_receipt(f,out)
                # Once stored, receipt replay is historical and survives later file edits.
                p.write_text('changed after accepted observation');before=self.sqlstate(f);again=f.core.execute('request_progress',q)
                self.assertTrue(again['ok'],again);self.assertEqual(again['receipt_id'],out['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def old_permissive_reservation(self,variant):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.with_predicate(profile,1);q=self.plan_req(f)
                if variant=='condition':q['action']['expected']['outputs']['batch-manifest']['probe']=True
                else:q['action']['expected']['date_scope']['end_inclusive']=1
                q['action_sha256']=f.module.digest(q['action'])
                controls=f.module.load_module('pm62_request_capture','memory_v62_requests.py')
                # Synthetic legacy-state fixture: recreate the admitted original
                # equality behavior through the public reservation route. No
                # immutable history is edited after this stored reservation.
                original_loader=f.module.load_module
                def fixture_loader(name,filename):
                    if filename=='memory_v62_requests.py':return controls
                    return original_loader(name,filename)
                with mock.patch.object(controls.RequestControl,'_json_equal',staticmethod(lambda a,b:a==b),create=True), \
                     mock.patch.object(f.module,'load_module',side_effect=fixture_loader):
                    out=f.core.execute('request_plan_action',q)
                self.assertTrue(out['ok'],out);before=self.sqlstate(f)
                self.unchanged_refusal(f,'request_status',CaptureTests().req(f),{'RECOVERY_REQUIRED'})
                progress={k:v for k,v in q.items() if k not in ('action','action_sha256')}
                progress.update(operation_id=str(uuid.uuid4()),progress={'completed_stages':[],
                    'remaining_stages':['catalogue','batch-manifest','draft-batch'],'next_action':'Reconcile the original invalid reservation explicitly.'},
                    action_observations=[{'action_id':q['action']['action_id'],'expected_observation_revision':0,
                    'state':'unknown','evidence':[],'reason':'No dispatch or new effect.'}])
                self.unchanged_refusal(f,'request_progress',progress,{'RECOVERY_REQUIRED'})
                self.assertEqual(before,self.sqlstate(f))

    def test_historical_weak_condition_is_not_permission_for_new_progress(self):
        self.old_permissive_reservation('condition')

    def test_historical_scope_type_mismatch_stays_preserved_but_unverified(self):
        self.old_permissive_reservation('scope')
